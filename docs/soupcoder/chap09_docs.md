
# Soup Coder — Docs

Back to the [overview](chap01_overview.md).

This chapter covers the project's written documentation: the root `README.md` and everything in `docs/`. The code
documents its own implementation in docstrings and comments. These docs cover only what no single file can say: how the
project is used, which functions and objects matter, and the few design decisions developers need to know.


## What docs are for

### Document the top level, not the implementation

Docs explain how the project is used and how its major pieces fit together. How a function works, how it handles edge
cases and why a line is written the way it is belong in the code, where they change together with it. A fact that the
code already shows, written again in `docs/`, has nothing keeping it in sync and drifts the moment the code changes.

Never put these in `docs/`:
- Folder and file layouts
- Step-by-step descriptions of what a function does
- Anything a reader could learn by opening the code

*Avoid:*

```markdown
## Layout

src/package/checkout/
├── cart.py         # the Cart class
├── payments/       # one module per payment provider
└── pricing.py      # discounts and totals
```

*Checked by: review*

### Keep docs short

In `docs/`, less is more, the opposite of "redundancy is good" in code. Explain the top-level picture and the most
important details, and stop there. Long documents go unread, and every extra sentence is one more thing that can go
stale. When a doc grows, cut it before splitting it.

*Checked by: review*


## The root README

### Keep `README.md` short

The root `README.md` is the entry point for a human reader. It says what the project does and why it exists, how to
install it, and gives one short example of its most common use. Everything beyond that lives in `docs/`, which the
README links to. A new contributor should be able to open the repository and understand what it is for within a minute.

*Checked by: review*


## The docs folder

### Lay out `docs/` as a hub, an inventory and a features folder

`docs/` always has the same layout:

```
docs/
├── README.md          # the hub
├── inventory.md       # the major objects and functions
├── features/          # one doc per major feature
│   ├── checkout.md
│   └── catalog.md
├── journal/           # agents' dated log of decisions and findings
│   ├── README.md      # the journal's landing page
│   └── 2026-10.md
└── soupcoder/         # this style guide
```

- `docs/README.md` is the hub: a few sentences on the project and a link to every other doc.
- `docs/inventory.md` lists the major functions and objects.
- `docs/features/` holds one doc per major feature, and nothing else.
- `docs/journal/` holds the agents' journal, one file per month, behind a landing page, `docs/journal/README.md`, that
  the hub links to (see [Chapter 13](chap13_agents.md)).

This layout is the whole of the documentation that explains the code, and it is fixed. No other file anywhere in
`docs/` explains the code: every feature doc goes in `features/`, so a reader always knows where to find one. The
journal is the one part of it that may grow without limit; the rest stays short.

Only major features get a doc: the parts people use directly, or whose design a developer needs to know before
changing them. Utilities and minor parts get none.

*Checked by: review*

### Keep project context in its own folders

Besides the documentation of the code, `docs/` may hold folders of context about the project itself, such as
`presentations/` for slides given about it or `guides/` for instructions aimed at the people who use its results.
Each kind of material gets its own folder, and the hub links to each folder in a section of its own, apart from the
code docs. These folders hold context, never a second explanation of the code: anything a developer needs in order
to use or change the code belongs in a feature doc or the inventory.

```
docs/
├── README.md
├── inventory.md
├── features/
├── journal/
├── soupcoder/
├── presentations/     # slides about the project
└── guides/            # instructions for the people who use its results
```

*Checked by: review*

### Link docs together like web pages

Docs link to each other wherever one mentions something another covers, so a reader can move through them like a
website. Every doc opens with a link back to the hub, and the hub links to every doc. Feature docs link to their
entries in the inventory, and inventory entries link to their feature doc. Links are relative, so a feature doc in
`features/` reaches the hub and the inventory through `../`.

```markdown
# Checkout

Back to the [docs home](../README.md).
```

*Checked by: review*

### Write code names in backticks

Every function, class, parameter and file named in a doc is written in backticks, exactly as it appears in the code,
such as `Cart.add_item` or `quantity`. A search for the name then finds the doc, so a rename can update it.

*Checked by: review*


## Feature docs

### Give every feature doc the same sections

A feature doc opens with one or two sentences on what the feature does and when to use it, then a usage section, then
an optional "How it works" section. The structure is fixed; what goes in each section is left to judgement, since it
depends on the feature.

~~~markdown
# Checkout

Back to the [docs home](../README.md).

Turns a customer's cart into a placed order. Use it once the catalog is loaded and the customer has picked items.

## Usage

```python
cart = Cart(customer_id=customer_id, currency=Currency.USD)
cart.add_item(product=product, quantity=2)
order = place_order(cart=cart, payment=payment)
```

For a full run, see `test_file` in [`cart.py`](../../src/package/checkout/cart.py). Every object above is described
in the [inventory](../inventory.md#cart).

## How it works

- **Prices are fixed when an item is added.** A cart stores each item's price at the moment it was added, so a price
  change during checkout never changes what the customer saw.
- **Totals are recomputed, never stored.** The total is derived from the items every time, so a cart can never hold a
  total that disagrees with its items.
~~~

*Checked by: review*

### Keep a feature doc to about one screen

A feature doc fits on about one screen. When it grows past that, cut what the code or the inventory already says
before adding anything new, and split it into two features only when it truly covers two.

*Checked by: review*

### Show usage with a short example and a link to the test

The usage section shows the common call in a code example of a few lines, so a reader sees how to use the feature
without leaving the page. It then links to the colocated test that shows the full picture. The test runs and the
example does not, so the example stays minimal, and the Soup Coder check before every PR confirms that each name it
uses still exists.

*Checked by: review*

### Keep "How it works" to the decisions developers need

A "How it works" section is optional, never required. When a feature has one, it holds only the top-level design and
the most important decisions a developer needs to know before changing the code, such as why an approach was chosen
over the obvious alternative. It never describes what the code itself shows.

*Checked by: review*


## The inventory

### List the major objects, then the major functions

`docs/inventory.md` is one list of the major functions and objects a user should be aware of, under two headings:
objects first, then functions. "Major" means a user calls or builds it directly; internal pieces are left to the code.

*Checked by: review*

### Write every inventory entry the same way

The inventory is where a major function or object gets its thorough documentation; its docstring in the code stays a
short reminder. Every entry has the same parts, in this order:

1. The name as the entry's heading.
2. The signature, in a code block.
3. A short paragraph explaining what it does.
4. Its sections. A function has **Arguments** and **Returns**, and an object has **Arguments** for its constructor and
   **Attributes** for its important stored fields. Leave out an empty section, such as Returns for a function that
   returns `None`.
5. A link to its feature doc, if it has one.

In each section, every item is a bullet giving the name and type as `name: type`, with its description on its own
line beneath it, after a blank line. The blank line keeps the description from rendering inline with the bullet. The
description is at most 120 characters, so it can say what a docstring's 70-character line cannot, such as how a value
is used, which inputs are valid, or what `None` means. A default appears only in the signature, so it is written in
one place.

Argument and attribute meanings live here, not in the feature docs. The signature and the names and types in each
section repeat the code, so the Soup Coder check before every PR compares them with the real code.

An object entry:

~~~markdown
## Objects

### `Cart`

```python
Cart(customer_id: str, *, currency: Currency, discount_by_category: Dict[str, float] | None = None)
```

Holds the items a customer intends to buy, with each item's price fixed at the moment it was added. An order is
placed from a cart with `place_order`, which closes the cart.

**Arguments**

- `customer_id: str`

  The customer who owns the cart. A customer has at most one open cart at a time.

- `currency: Currency`

  Currency every price in the cart is held in. An item priced in another currency is converted when it is added.

- `discount_by_category: Dict[str, float] | None`

  Fraction taken off each category's prices, such as `{"Toys": 0.2}`. `None` applies no discounts.

**Attributes**

- `items: List[LineItem]`

  The items in the cart, in the order they were added, each with its quantity and fixed price.

- `is_open: bool`

  Whether the cart can still change. Placing an order closes it, and a closed cart rejects every edit.

See [Checkout](features/checkout.md).
~~~

A function entry:

~~~markdown
## Functions

### `compute_order_total`

```python
compute_order_total(items: List[LineItem], *, shipping: float = 0.0) -> float
```

Adds up the price of every line item plus shipping, rounded to the cent. It reads only the prices stored on the items,
so the total never depends on the current price list.

**Arguments**

- `items: List[LineItem]`

  The items to total. An empty list totals to the shipping cost alone.

- `shipping: float`

  Shipping cost, added once to the whole order, in the cart's currency.

**Returns**

- `float`

  The order total in the cart's currency, rounded to two decimal places.

See [Checkout](features/checkout.md).
~~~

*Checked by: review*


## Summary

The code documents its implementation; `docs/` documents only the top level, and keeps it short. The root `README.md`
says what the project is and points to `docs/`. The code is explained only by the hub `README.md`, `inventory.md` and
a `features/` folder with one doc per major feature, and every doc links back to the hub. Other folders in `docs/` may
hold context about the project, such as presentations, but never explain the code. A feature doc fits on about one
screen, shows usage in a few lines plus a link to the test, and may explain its key design decisions. The
inventory lists the major objects and functions, each with its signature, a short paragraph, and its arguments,
returns or attributes, each with its type and a description of at most 120 characters.
