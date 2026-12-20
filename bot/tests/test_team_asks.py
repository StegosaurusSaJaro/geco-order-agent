from pathlib import Path
import re

import pytest

from conftest import scalar
from geco_bot.team import agents, answers, asks, changes, context, lookups, runner, store, topics
from geco_bot.team.asks import ChatRead
from geco_bot.team.lookups import Ask
from test_team_sql import staff_call
from test_team_store import AS_OF, _seed_prototype

REAL_READ = asks.read_message
BUYER_TEXT = "zebra-crossing-buyer-note"
BUSINESS_FIGURE = "5,906.30"
NAMES = asks.Names(
    products=(
        {"sku": "DRY-OAT-1L", "name": "Oat Milk", "category": "dairy", "aliases": []},
        {"sku": "DRY-WHL-1L", "name": "Fresh Milk", "category": "dairy", "aliases": []},
        {"sku": "DRY-CRM-1L", "name": "Whipping Cream", "category": "dairy", "aliases": []},
        {"sku": "COF-ARB-1K", "name": "Arabica Beans", "category": "coffee_tea", "aliases": []},
    ),
    accounts=("Bayview Demo Hotel", "Bistro Verde", "Third Wave Roastery"),
    events=("Christmas",),
    suppliers=("Dairy Direct Co",),
)


@pytest.fixture(autouse=True)
def legacy_chat_path():
    yield


def _ask_goal(db, text="how is it going with the oat milk?") -> int:
    return staff_call(db, "select create_goal('question', %s)", text)


def _handle(db, monkeypatch, read, text="anything", fallback=None):
    _seed_prototype(db)
    goal_id = _ask_goal(db, text)
    monkeypatch.setattr(asks, "read_message", lambda *_a, **_k: read)
    if fallback is not None:
        monkeypatch.setattr(agents, "invoke_llm", lambda *_a, **_k: fallback)
    result = runner.handle_goal(db, goal_id, AS_OF)
    return result["reply"], result["reply_view"], goal_id


def _topic(topic: str) -> ChatRead:
    return ChatRead(answer="records", asks=[Ask(about="topic", topic=topic)])


def test_records_route_writes_the_answer_from_code(db, monkeypatch):
    reply, view, goal_id = _handle(db, monkeypatch, _topic("low_stock"))

    assert view["key"] == "records"
    assert isinstance(view["follow_ups"], list)
    assert view["advice_only"] is True and view["items"] == []
    assert scalar(db, "select reply from goals where id = %s", goal_id) == reply


def test_old_shape_view_is_a_subset_of_the_new_one(db, monkeypatch):
    _, view, goal_id = _handle(db, monkeypatch, _topic("low_stock"))
    old_shape = {"advice_only": True, "items": [], "missed_work": [], "refused_items": []}

    assert old_shape.items() <= view.items()
    store.save_goal_reply(db, goal_id, "Old", old_shape, finished=True)
    assert store.load_goal(db, goal_id)["reply_view"] == old_shape


def test_several_asks_answer_in_order_with_a_blank_line(db, monkeypatch):
    read = ChatRead(answer="records", asks=[Ask(about="topic", topic="low_stock"), Ask(about="topic", topic="events"), Ask(about="topic", topic="offers"), Ask(about="topic", topic="signups")])
    reply, view, _ = _handle(db, monkeypatch, read)
    expected = [topics.answer_topic(db, topic, AS_OF).text for topic in ("low_stock", "events", "offers")]

    assert reply == "\n\n".join([*expected, asks.CUT_OFF])
    assert len(view["follow_ups"]) <= 3


def test_one_failing_lookup_keeps_the_others(db, monkeypatch):
    real = topics.answer_topic

    def flaky(db_, topic, as_of):
        if topic == "events":
            raise RuntimeError("boom")
        return real(db_, topic, as_of)

    monkeypatch.setattr(topics, "answer_topic", flaky)
    read = ChatRead(answer="records", asks=[Ask(about="topic", topic="low_stock"), Ask(about="topic", topic="events")])
    reply, _, _ = _handle(db, monkeypatch, read)
    first, second = reply.split("\n\n")

    assert first == real(db, "low_stock", AS_OF).text
    assert second == "I could not look up events just now."


def test_event_stock_route_is_unchanged(db, monkeypatch):
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="event_stock", event_names=["Christmas"]))

    assert "Christmas" in reply
    assert view["advice_only"] is True


def test_prepare_route_uses_the_fixed_plan(db, monkeypatch):
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="prepare"))

    assert view["key"] == "prepare"
    assert view["items"]


@pytest.mark.parametrize("answer, key", [("offer_recipients", "offer_recipients"), ("progress", "progress"), ("why_amount", "why_amount")])
def test_the_other_code_routes(db, monkeypatch, answer, key):
    _, view, _ = _handle(db, monkeypatch, ChatRead(answer=answer, sku="DRY-OAT-1L"))

    assert view["key"] == key


def test_change_and_button_routes(db, monkeypatch):
    _, view, _ = _handle(db, monkeypatch, ChatRead(answer="point_to_button", button="Approve"))
    assert view["key"] == "point_to_button"
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="change"))
    assert reply and view["advice_only"] is not None


def test_ask_what_meant_shows_the_ai_question(db, monkeypatch):
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="ask_what_meant", question="Which week do you mean?"))

    assert reply == "Which week do you mean?"
    assert view["key"] == "ask_what_meant"


def test_talk_shows_clean_words_only(db, monkeypatch):
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="talk", talk="Hello! Glad to help."))

    assert reply == "Hello! Glad to help."
    assert view["key"] == "talk"


@pytest.mark.parametrize("words", ["We sold 5 cartons today.", "We sold five cartons today.", "Our Oat Milk is doing well.", "Bayview Demo Hotel says hi.", "Dairy Direct Co is on it.", "Merry Christmas to you.", ""])
def test_talk_with_a_figure_or_name_is_replaced(words):
    reply, _ = asks.talk_reply(ChatRead(answer="talk", talk=words), NAMES)

    assert reply == asks.TALK_FALLBACK


def test_not_in_records_falls_back_once(db, monkeypatch):
    calls = []

    def fake(_agent, _model, _instruction, _prompt, schema):
        calls.append(schema)
        return context.ChatDecision(answer="cannot_help")

    _seed_prototype(db)
    goal_id = _ask_goal(db)
    monkeypatch.setattr(asks, "read_message", lambda *_a, **_k: ChatRead(answer="not_in_records"))
    monkeypatch.setattr(agents, "invoke_llm", fake)
    result = runner.handle_goal(db, goal_id, AS_OF)

    assert calls == [context.ChatDecision]
    assert result["reply"].startswith("I don't have that in our records.")
    assert result["reply_view"]["key"] == "not_in_records"
    assert len(result["reply_view"]["follow_ups"]) == 3


def test_an_ask_no_lookup_can_answer_falls_back(db, monkeypatch):
    read = ChatRead(answer="records", asks=[Ask(about="topic"), Ask(about="product"), Ask(about="account")])
    reply, view, _ = _handle(db, monkeypatch, read, fallback=context.ChatDecision(answer="cannot_help"))

    assert reply.startswith("I don't have that in our records.")


def test_both_models_failing_goes_to_the_old_path_once(db, monkeypatch):
    calls = []

    def fake(_agent, model, _instruction, _prompt, schema):
        calls.append(schema)
        if schema is ChatRead:
            raise RuntimeError("down")
        return context.ChatDecision(answer="cannot_help")

    _seed_prototype(db)
    goal_id = _ask_goal(db)
    monkeypatch.setattr(asks, "read_message", REAL_READ)
    monkeypatch.setattr(agents, "invoke_llm", fake)
    result = runner.handle_goal(db, goal_id, AS_OF)

    assert calls == [ChatRead, ChatRead, context.ChatDecision]
    assert result["reply"].startswith("I don't have that in our records.")


def test_nonsense_in_every_field_does_not_crash(db, monkeypatch):
    nonsense = Ask(about="sales", sku="???", account="!!!", category="zzz", details=["stock"], measure="units", group_by="day", period="dates", compare_to="last_year", start="never", end="soon", rank_by="margin", order="lowest", limit=-5)
    reply, view, _ = _handle(db, monkeypatch, ChatRead(answer="records", asks=[nonsense]), text="show me everything")

    assert reply
    assert view["key"] in ("records", "not_in_records")


def test_prompt_holds_no_business_figure_and_no_buyer_text(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask_goal(db, "and last month?")
    store.save_goal_reply(db, _ask_goal(db, "how much did we sell?"), f'We sold {BUSINESS_FIGURE} USD. A Buyer asked "{BUYER_TEXT}" and Oat Milk is at 117.', {"advice_only": True, "items": [], "missed_work": [], "refused_items": []}, finished=True)
    goal = store.load_goal(db, goal_id)
    data = context.load_briefing_data(db, AS_OF)
    prompt = asks.build_prompt(db, goal, AS_OF, data)

    assert BUSINESS_FIGURE not in prompt and "117" not in prompt and BUYER_TEXT not in prompt
    assert "how much did we sell?" in prompt and "and last month?" in prompt
    assert "Oat Milk | dairy" in prompt
    assert "{topics}" not in asks.INSTRUCTIONS and "{changes}" not in asks.INSTRUCTIONS
    assert "- low_stock:" in asks.INSTRUCTIONS and "Use `answer` = `change`" in asks.INSTRUCTIONS


def test_schema_has_no_long_list_of_allowed_values():
    def enums(node):
        if isinstance(node, dict):
            if "enum" in node:
                yield len(node["enum"])
            for value in node.values():
                yield from enums(value)
        elif isinstance(node, list):
            for value in node:
                yield from enums(value)

    assert max(enums(ChatRead.model_json_schema())) <= 15
    assert set(asks.TOPIC_HELP) == set(lookups.TOPIC_NAMES)


SEED = (Path(__file__).resolve().parents[2] / "supabase" / "seed.sql").read_text(encoding="utf-8")
REAL = asks.Names(
    products=tuple({"sku": m[1], "name": m[2], "category": m[3], "aliases": re.findall(r"'([^']*)'", m[4])} for m in re.finditer(r"\('([A-Z0-9-]+)', '([^']+)', '(\w+)', '\w+', [\d.]+, ARRAY\[([^\]]*)\]\)", SEED)),
    accounts=tuple(re.findall(r"\('1000000\d-[^']*', '([^']+)', '\w+', \d, ", SEED)) + ("Sunbeam Demo Cafe", "Bayview Demo Hotel"),
    events=("Christmas",),
    suppliers=("Dairy Direct Co",),
)
OAT, SOY, ARABICA, THIRD_WAVE, KAPE, HARBORFRONT = "DRY-OAT-1L", "DRY-SOY-1L", "COF-ARB-1K", "Third Wave Roastery", "Kapé Corner", "Harborfront Dining Co."
ORDINARY_SENTENCES = [
    "how is coffee selling", "what sold this morning", "sales by group of products", "how many cafe accounts ordered", "what is the grand total",
    "range of sales this week", "how are medium orders", "water sales", "bag sales", "extra sales", "sales of the third week", "sales of fresh items",
    "clear sales", "bread sales", "tea sales", "sales from manila", "what is the price of oat milk this morning",
]


def _sales(**fields) -> Ask:
    return Ask(**{"about": "sales", "measure": "sales", "group_by": "total", "period": "this_month", **fields})


def _complete(asks_in, text, recent="", names=REAL):
    return asks._complete(asks_in, text, recent, names)


def _fields(out):
    return [o if isinstance(o, str) else (o.sku, o.account, o.category, o.group_by) for o in out]


@pytest.mark.parametrize("text", ORDINARY_SENTENCES)
def test_ordinary_words_name_nothing(text):
    (ask,) = _complete([_sales()], text)

    assert (ask.account, ask.category) == (None, None)
    assert ask.sku in (None, OAT if "oat milk" in text else None)


def test_a_two_word_run_unique_to_one_item_names_it():
    (ask,) = _complete([_sales()], "what is the single origin trend")

    assert ask.sku == "COF-ETH-1K"


def test_every_full_name_and_alias_names_its_item_or_nothing():
    wrong = []
    for field in ("sku", "account"):
        items = asks._items(REAL, field)
        for key, _, terms in items:
            for term in terms:
                named = asks._named(f"sales of {term}", items)
                if named and named != [key]:
                    wrong.append((term, named))

    assert not wrong


def test_one_named_item_fills_each_empty_field_unless_an_ask_carries_it():
    (product,) = _complete([_sales()], "how much oat milk did we sell")
    (account,) = _complete([Ask(about="account")], "how is Third Wave doing")
    (category,) = _complete([_sales()], "sales of dairy")
    carried = [Ask(about="topic", topic="low_stock"), _sales(sku=OAT), _sales()]

    assert (product.sku, account.account, category.category) == (OAT, THIRD_WAVE, "dairy")
    assert [getattr(a, "sku", None) for a in _complete(carried, "low stock and oat milk sales")] == [None, OAT, None]


def test_a_ranking_is_never_filled_with_the_item_it_groups_by():
    (by_product,) = _complete([_sales(group_by="product")], "what sells best besides oat milk")
    (by_category,) = _complete([_sales(group_by="product")], "best dairy this month")
    (by_account,) = _complete([_sales(group_by="account")], "who is the top account, Third Wave?")
    (by_group,) = _complete([_sales(group_by="category")], "which dairy sells best")

    assert (by_product.sku, by_category.category, by_account.account, by_group.category) == (None, None, None, None)


def test_an_account_is_not_added_to_a_product_ask_unless_named():
    (ask,) = _complete([Ask(about="product", sku=OAT, details=["price"])], "what is the price of oat milk this morning")

    assert ask.account is None


def test_several_named_become_one_ask_each_in_the_order_named():
    split = _complete([_sales(group_by="product")], "did soy milk or oat milk sell better this month")
    accounts = _complete([_sales(sku=OAT, group_by="account")], "who bought more oat milk, Third Wave or Kape Corner?")

    assert _fields(split) == [(SOY, None, None, "total"), (OAT, None, None, "total")]
    assert _fields(accounts) == [(OAT, THIRD_WAVE, None, "total"), (OAT, KAPE, None, "total")]


def test_four_named_ask_which_one():
    (question,) = _complete([_sales()], "compare oat milk, soy milk, decaf and matcha sales")

    assert question.startswith("Which product do you mean: ")


def test_the_ai_choice_stays_for_a_typo_or_a_nickname():
    kept = [
        _complete([_sales(sku=ARABICA)], "sales of arabika this month"),
        _complete([_sales(account=KAPE)], "sales of kape this month"),
        _complete([_sales(account=HARBORFRONT)], "sales for harbourfront"),
        _complete([_sales(sku=SOY)], "how is the soya selling"),
    ]

    assert [(o.sku, o.account) for (o,) in kept] == [(ARABICA, None), (None, KAPE), (None, HARBORFRONT), (SOY, None)]


def test_a_follow_up_keeps_the_subject_from_the_recent_messages():
    ask = _sales(sku=OAT, period="last_month")

    assert _complete([ask], "and last month?", "how much oat milk did we sell? You sold 5 cartons of Oat Milk") == [ask]


def test_a_plainly_named_other_item_replaces_the_ai_choice_even_when_it_was_in_the_recent_messages():
    (named,) = _complete([_sales(sku=OAT)], "what about soy milk?", "sales of oat milk")

    assert named.sku == SOY


def test_one_lone_word_never_swaps_the_ai_choice():
    (ask,) = _complete([_sales(sku=OAT)], "what about arabica?", "sales of oat milk")

    assert ask.sku == OAT


@pytest.mark.parametrize("text", ["and in the third week?", "and the range over the year?", "how much of it went to coffee shops?", "show it as a group total"])
def test_a_follow_up_with_a_stray_word_keeps_the_subject(text):
    (kept,) = _complete([_sales(sku=OAT)], text, "how much oat milk did we sell?")
    (account,) = _complete([_sales(account=HARBORFRONT)], text, f"how is {HARBORFRONT} doing?")

    assert (kept.sku, account.account) == (OAT, HARBORFRONT)


@pytest.mark.parametrize("text,sku", [("how is the soy doing", SOY), ("how is the oat doing", OAT), ("how is oat mlk doing", OAT)])
def test_one_short_word_of_the_name_keeps_the_ai_choice(text, sku):
    (ask,) = _complete([_sales(sku=sku)], text)

    assert ask.sku == sku


def test_a_choice_nobody_named_is_asked_about():
    (one,) = _complete([Ask(about="product", sku=ARABICA, details=["stock"])], "how much do we have?")

    assert one == "Which product do you mean?"


def test_a_value_not_in_our_lists_is_left_to_the_lookup():
    ask = _sales(sku="???", account="!!!", category="zzz")

    assert _complete([ask], "how much oat milk do we have?") == [ask]


@pytest.mark.parametrize("question", ["Do you mean 5 or 6?", "Is it five or six?", "Do you mean Oat Milk or Soy Milk?", "Which Account, Third Wave?", ""])
def test_a_question_with_a_figure_or_a_name_is_replaced(question):
    reply, view = asks.question_reply(ChatRead(answer="ask_what_meant", question=question), REAL)

    assert reply == answers.ask_what_meant()[0]
    assert view["key"] == "ask_what_meant"


@pytest.mark.parametrize("words", ["Stock looks healthy today.", "Yes, we are open on Sundays.", "Your last order arrived.", "Prices are free.", "Deliveries are fast.", "We are busy.", "We are busier on Fridays.", "It is the busiest week."])
def test_talk_with_a_business_word_is_replaced(words):
    reply, _ = asks.talk_reply(ChatRead(answer="talk", talk=words), REAL)

    assert reply == asks.TALK_FALLBACK


def test_an_answer_and_an_unclear_part_end_with_one_line(db, monkeypatch):
    read = ChatRead(answer="records", asks=[Ask(about="topic", topic="low_stock"), Ask(about="account")])
    reply, _, _ = _handle(db, monkeypatch, read)

    assert reply.endswith(f"\n\n{asks.UNCLEAR_PART}")
    assert asks.CUT_OFF not in reply


def test_more_than_three_asks_end_with_the_cut_off_line_only(db, monkeypatch):
    read = ChatRead(answer="records", asks=[Ask(about="topic", topic="low_stock"), Ask(about="account"), Ask(about="topic", topic="events"), Ask(about="topic", topic="offers")])
    reply, _, _ = _handle(db, monkeypatch, read)

    assert reply.endswith(f"\n\n{asks.CUT_OFF}")
    assert asks.UNCLEAR_PART not in reply


def test_a_split_into_four_asks_is_cut_to_three(db, monkeypatch):
    read = ChatRead(answer="records", asks=[_sales(group_by="product"), Ask(about="topic", topic="low_stock"), Ask(about="topic", topic="events")])
    reply, _, _ = _handle(db, monkeypatch, read, text="did oat milk or arabica beans sell better, and any low stock or events?")

    assert reply.endswith(asks.CUT_OFF)


def test_a_change_failing_after_the_read_is_not_run_again(db, monkeypatch):
    calls = []

    def fake(_agent, _model, _instruction, _prompt, schema):
        calls.append(schema)
        return context.ChatDecision(answer="cannot_help")

    def boom(*_a, **_k):
        raise RuntimeError("connection dropped")

    _seed_prototype(db)
    goal_id = _ask_goal(db, "set oat milk stock to 40")
    monkeypatch.setattr(asks, "read_message", lambda *_a, **_k: ChatRead(answer="change"))
    monkeypatch.setattr(changes, "answer_changes", boom)
    monkeypatch.setattr(agents, "invoke_llm", fake)

    with pytest.raises(RuntimeError, match="connection dropped"):
        runner.handle_goal(db, goal_id, AS_OF)
    assert calls == []


def test_the_read_keeps_the_list_caps_and_cuts_a_longer_one():
    read = ChatRead.model_validate({"answer": "change", "question": "q" * 300, "event_names": list("abcdefgh"), "change_requests": [{"kind": "stock", "sku": "A", "quantity": 1}] * 9, "asks": [{"about": "topic", "topic": "events"}] * 4})

    assert (len(read.question), len(read.event_names), len(read.change_requests), len(read.asks)) == (200, 5, 3, 4)


def test_the_unused_view_type_is_gone():
    assert not hasattr(runner, "LookupReplyView")


def test_accent_is_ignored_in_both_directions(db):
    assert lookups.find_account(db, "Kape Corner")[0]["label"] == "Kapé Corner"
    assert lookups.NORMALISE("Kapé Corner") == lookups.NORMALISE("kape corner")


def test_cost_without_a_tier_price_prints_no_empty_margin_line(db):
    with db.pool.connection() as conn:
        conn.execute("update products set cost = 5.00 where sku = 'DRY-OAT-1L'")
        conn.execute("delete from tier_prices where sku = 'DRY-OAT-1L'")
    text = lookups.answer(db, Ask(about="product", sku="DRY-OAT-1L", details=["cost_and_margin"]), AS_OF).text

    assert "5.00 USD" in text
    assert "Margin" not in text


C1_SENTENCES = [
    "how is coffee selling", "what sold this morning", "sales by group of products", "how many cafe accounts ordered", "what is the grand total",
    "range of sales this week", "how are medium orders", "water sales", "bag sales", "extra sales", "sales of the third week", "sales of fresh items",
    "what is the single origin trend", "clear sales", "bread sales",
]


def _unique_account_words():
    accounts = REAL.accounts
    pairs = []
    for account in accounts:
        for word in lookups.NORMALISE(account).split():
            owners = [a for a in accounts if word in lookups.NORMALISE(a).split()]
            if len(word) >= asks.MIN_ACCOUNT_WORD_CHARS and owners == [account]:
                pairs.append((account, word))
    return pairs


def test_two_empty_asks_with_two_named_items_give_one_ask_each():
    two = _complete([_sales(), _sales()], "did oat milk and soy milk sell better this month")
    one_empty = _complete([_sales(sku=OAT), _sales()], "did oat milk and soy milk sell better this month")

    assert _fields(two) == [(OAT, None, None, "total"), (SOY, None, None, "total")]
    assert _fields(one_empty) == [(OAT, None, None, "total"), (SOY, None, None, "total")]


def test_nothing_is_added_when_every_named_item_is_carried():
    out = _complete([_sales(sku=OAT), _sales(sku=SOY)], "did oat milk and soy milk sell better this month")

    assert _fields(out) == [(OAT, None, None, "total"), (SOY, None, None, "total")]


@pytest.mark.parametrize("account,word", _unique_account_words())
def test_a_capitalised_word_of_one_account_name_fills_an_empty_account(account, word):
    (ask,) = _complete([_sales()], f"did {word.capitalize()} order anything this week?")

    assert ask.account == account


@pytest.mark.parametrize("text", C1_SENTENCES + ["what sold this morning", "the grand total", "Morning sales", "did HARBORFRONT order this week?", "Hello. Harborfront ordered?"])
def test_ordinary_or_misplaced_capitals_fill_no_account(text):
    (ask,) = _complete([_sales()], text)

    assert ask.account is None


TITLE_CASE_SENTENCES = [
    "What Is The Grand Total This Month?",
    "What Is the Grand Total This Month?",
    "Did Sales Dip On Monday This Week?",
    "How Did Orders Look In December?",
    "Did The Christmas Menu Sell Well?",
    "Is Dairy Direct Late Again?",
    "Is The Hotel Desk Covered This Week?",
    "Did The Group Order Anything This Week?",
]
SENTENCE_START_TEXTS = [
    "sales were up - Harborfront looked best",
    "sales were up \u2013 Harborfront looked best",
    "sales were up \u2014 Harborfront looked best",
    "the question was: Harborfront or morning?",
]


@pytest.mark.parametrize("text", TITLE_CASE_SENTENCES + SENTENCE_START_TEXTS)
def test_title_case_talk_and_a_word_after_a_colon_or_dash_fill_no_account(text):
    (ask,) = _complete([_sales()], text)

    assert ask.account is None


@pytest.mark.parametrize("text", ["Is Harborfront late?", "did Harborfront order anything this week?"])
def test_a_lone_capitalised_account_word_still_fills_the_account(text):
    (ask,) = _complete([_sales()], text)

    assert ask.account == HARBORFRONT


def test_a_capitalised_account_word_never_replaces_the_ai_choice():
    (out,) = _complete([_sales(account=HARBORFRONT)], "did Crestview order anything this week?")

    assert out == "Which Account do you mean?"


def test_a_long_talk_reply_is_replaced():
    reply, _ = asks.talk_reply(ChatRead(answer="talk", talk="Wonderful. " * 30), REAL)

    assert reply == asks.TALK_FALLBACK


def test_a_word_of_a_named_product_does_not_name_an_account():
    (ask,) = _complete([_sales()], "how are sales of House Espresso Arabica Beans doing this month")

    assert (ask.sku, ask.account) == ("COF-ARB-1K", None)


def test_digits_do_not_make_a_sentence_look_title_case():
    (harborfront,) = _complete([_sales()], "did Harborfront ship 40 cases on 12/15?")
    (title_case,) = _complete([_sales()], "What Is The Grand Total This Month?")
    assert harborfront.account == HARBORFRONT
    assert title_case.account is None


def test_complete_removes_repeated_question_text():
    out = _complete([_sales(sku=ARABICA), _sales(sku=ARABICA)], "how much do we have?")
    assert out == ["Which product do you mean?"]
