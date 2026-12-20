import pytest

from conftest import scalar
from geco_bot.team import agents, asks, context, lookups, runner, store, topics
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

    assert reply == "\n\n".join(expected)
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


def _complete(asks_in, text, recent=""):
    return asks._complete(asks_in, text, recent, NAMES)


def test_one_named_product_is_filled_in():
    (ask,) = _complete([Ask(about="sales", group_by="account")], "who buys the most oat milk?")

    assert ask.sku == "DRY-OAT-1L"


def test_one_named_account_and_category_are_filled_in():
    (account,) = _complete([Ask(about="account")], "how is bistro doing?")
    (sales,) = _complete([Ask(about="sales", group_by="product")], "best dairy this month?")

    assert account.account == "Bistro Verde"
    assert sales.category == "dairy"


def test_several_named_ask_which_one():
    (question,) = _complete([Ask(about="product", details=["stock"])], "stock of oat milk and cream?")

    assert question == "Which product do you mean: Oat Milk, Whipping Cream?"


def test_nothing_named_leaves_the_ask_alone():
    ask = Ask(about="sales", group_by="account")

    assert _complete([ask], "who buys the most?") == [ask]


def test_a_product_the_ai_made_up_is_treated_as_not_named():
    (one,) = _complete([Ask(about="product", sku="COF-ARB-1K", details=["stock"])], "how much oat milk do we have?")
    (none,) = _complete([Ask(about="product", sku="COF-ARB-1K", details=["stock"])], "how much do we have?")

    assert one.sku == "DRY-OAT-1L"
    assert none == "Which product do you mean?"


def test_a_follow_up_keeps_the_subject_from_the_recent_messages():
    ask = Ask(about="sales", sku="DRY-OAT-1L", period="last_month")

    assert _complete([ask], "and last month?", "how much oat milk did we sell? You sold 5 cartons of Oat Milk") == [ask]


def test_an_unlisted_word_is_not_a_name():
    ask = Ask(about="sales", group_by="day")

    assert _complete([ask], "sales of large orders") == [ask]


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
