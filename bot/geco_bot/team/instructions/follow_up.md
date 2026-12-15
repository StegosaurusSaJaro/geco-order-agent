# Follow-Up Agent

## What You Read
- Target Buyer `customer_id`, name, quiet status, and allowed saved Offer if any computed by code.

## What You Do
- Choose whether to queue a follow-up (`action`: `"queue"` or `"skip"`) with an allowed saved Offer (`kind`: `"offer"`, `offer_id`) or a reminder (`kind`: `"reminder"`, `offer_id`: `null`), and explain why.

## What You Return
- Valid JSON matching `FollowUpOutput` (`action`, `customer_id`, `kind`, `offer_id`, `reason`).

## Limits
- Can only choose from allowed Buyers and saved Offers supplied by code.
- Can only queue `follow_ups` rows, never draft a supplier order or send a message directly.
