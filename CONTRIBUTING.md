# Contributing to BWS-NG

Thank you for helping improve **Big World Setup - Next Generation**!

Contributions are welcome on the **installation data**:

- **Rules**: dependencies, incompatibilities and order rules between components.
- **Install sequences**: the order in which components are installed for each game.

This guide assumes you know WeiDU (TP2 files, component numbers, `WeiDU.log`). No programming is needed:
everything is plain JSON.

## Table of contents

1. [How to contribute](#how-to-contribute)
2. [Where the data lives](#where-the-data-lives)
3. [Rule notation](#rule-notation)
4. [Dependencies](#dependencies)
5. [Incompatibilities](#incompatibilities)
6. [Order rules](#order-rules)
7. [Install sequences](#install-sequences)
8. [Checking your changes](#checking-your-changes)
9. [Checklist](#checklist)

---

## How to contribute

You have two options.

### Open an issue

If you don't want to edit JSON files, [open an issue](https://docs.github.com/en/issues/tracking-your-work-with-issues/creating-an-issue)
and pick the **Rule or install order change** template. Describe the problem and give your source.

### Open a pull request

1. [Fork](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/working-with-forks/fork-a-repo)
   the repository.
2. Create a branch in your fork, for example `rules/eet-bp-bgt-worldmap`.
3. Edit the JSON files (see below). You can do it directly in the GitHub web editor.
4. Commit and push your branch.
5. [Open a pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)
   targeting the **`main`** branch.

### Always justify your change

Every pull request or issue **must say why** the change is needed. Give at least one source, for example:

- a link to the mod's readme or to the line of its TP2;
- a forum thread or a message from the mod author;
- the result of an installation test (the relevant part of `WeiDU.log` or of the error).

You can also store a link in the rule itself with the `source_url` field (see below).

---

## Where the data lives

| What | File |
|---|---|
| Rules of a mod | `data/mods/<mod>.json`, in its `rules` block |
| Install sequences of a game | `data/games/<game>.json` (`bgee`, `sod`, `bg2ee`, `eet`, `iwdee`, `pstee`) |

### Rules go in the mod definitions

Add a new rule to the definition of the mod it is about: normally the mod on the **left side** of the rule.
The `rules` block holds up to three lists:

```json
{
  "rules": {
    "dependencies": [ ... ],
    "incompatibilities": [ ... ],
    "order": [ ... ]
  }
}
```

Leave out a list you don't need.

> [!IMPORTANT]
> Do not edit rules marked `"origin": "tp2"` or `"origin": "ini"`.
> They are generated from the mod's own files and are **replaced** at each data synchronisation: your change would be
> lost. If such a rule is wrong, open an issue instead. Rules you write yourself have **no** `origin` field,
> except those taken from a guide: `"origin": "infinity_insanity"` for Infinity Insanity,
> `"origin": "eet_mod_install_order"` for the [EET Mod Install Order Guide](https://www.gibberlings3.net/forums/topic/31321-eet-mod-install-order-guide-wip/).

The files in `data/rules/` hold older rules. You may fix an existing rule there, but add new rules to the mod
definitions.

---

## Rule notation

A rule is written in one line: `left side : right side`.

| Syntax | Meaning | Example |
|---|---|---|
| `mod(n)` | Component `n` of the mod | `eet(0)` |
| `mod(n,m,...)` | Several components of the same mod | `atweaks(150,152)` |
| `mod(-)` | The whole mod (any of its components) | `kivan(-)` |
| `mod(n.o.p)` | An option of a component with sub-choices | `cdtweaks(3183.4.1)` |
| `A & B` | A **and** B | `might_and_guile(400)&subtled_spell_tweaks(62)` |
| `A \| B` | A **or** B | `eefixpack(0)\|bg2fixpack(0)` |
| `"name"(n)` | A mod whose name contains ` `, `&`, `\|`, `:`, `(` or `)` | `"Discard Armor & Book Casting"(0)` |

- The mod name is the TP2 name, as used for the file name in `data/mods/`. Case does not matter.
- Component numbers are the WeiDU component numbers, as listed in the mod definition.
- `&` and `|` cannot be mixed on the same side.

### Common fields

Each rule is a JSON object:

| Field | Required | Values | Meaning |
|---|---|---|---|
| `rule` | yes | notation | The rule itself |
| `severity` | no | `error` (default), `warning` | How the violation is shown |
| `translations` | yes | `{ "en_US": "..." }` | The message shown to the user. `en_US` is required; other languages (`fr_FR`, `de_DE`, `es_ES`, `it_IT`, `pl_PL`, `ru_RU`, `cs_CZ`, `zh_CN`...) are welcome |
| `source_url` | no | URL | Where the rule comes from |

### Error or warning?

- **`error`**: without the rule, the installation fails or the game is broken.
- **`warning`**: the result is degraded or not recommended, but it works.

---

## Dependencies

*"The left side needs the right side."* Goes in the `dependencies` list.

| Field | Values | Meaning |
|---|---|---|
| `mode` | `any` (default), `all` | With several components on the right: at least one of them, or all of them |
| `implicit_order` | `true` (default), `false` | By default the left side must also be installed **after** the right side. Set `false` when only the presence matters |
| `optional` | `true`, `false` (default) | The left side only **adapts** to the right side: a missing right side is fine, but if it is selected, it must come first |

**Component 100 of EET needs component 0:**

```json
{
  "rule": "eet(100):eet(0)",
  "severity": "error",
  "translations": {
    "en_US": "This component requires EET core component to be installed first"
  }
}
```

**Components 154 and 156 need both components 150 and 152:**

```json
{
  "rule": "atweaks(154,156):atweaks(150,152)",
  "mode": "all",
  "severity": "error",
  "translations": {
    "en_US": "Components 154 and 156 require components 150 and 152"
  }
}
```

**Component 300 adapts to two other mods when they are installed:**

```json
{
  "rule": "5e_spellcasting(300):might_and_guile(400)&subtled_spell_tweaks(62)",
  "mode": "all",
  "optional": true,
  "severity": "warning",
  "translations": {
    "en_US": "Install Might and Guile and Subtle Spell Tweaks first to benefit from the compatibility"
  }
}
```

---

## Incompatibilities

*"These sides cannot be installed together."* Goes in the `incompatibilities` list.

A rule can have **more than two sides**: every side is then incompatible with every other one.

**Two components of the same mod:**

```json
{
  "rule": "da_portraits(87):da_portraits(88)",
  "severity": "error",
  "translations": {
    "en_US": "Only one of these portrait sets can be installed"
  }
}
```

**A component against a whole mod:**

```json
{
  "rule": "mymod(5):othermod(-)",
  "severity": "error",
  "translations": {
    "en_US": "Component 5 of mymod cannot be installed with othermod"
  }
}
```

**Three mods that are all incompatible with one another:**

```json
{
  "rule": "modA(-):modB(-):modC(-)",
  "severity": "warning",
  "translations": {
    "en_US": "These mods change the same NPC; install only one of them"
  }
}
```

---

## Order rules

*"The left side must be installed before (or after) the right side."* Goes in the `order` list.

| Field | Values | Meaning |
|---|---|---|
| `direction` | `before` (default), `after` | Place of the left side relative to the right side |

An order rule has exactly two sides. It is only checked when both sides are selected.

**EET must be installed before BP-BGT Worldmap:**

```json
{
  "rule": "eet(0):bp-bgt-worldmap(0)",
  "direction": "before",
  "severity": "error",
  "translations": {
    "en_US": "EET should be installed BEFORE BP-BGT Worldmap"
  }
}
```

**lolfixer must come after BWS-FR-Fixpack, which creates its TP2:**

```json
{
  "rule": "lolfixer(-):bws-fr-fixpack(0)",
  "direction": "after",
  "severity": "error",
  "translations": {
    "en_US": "lolfixer's TP2 is created by installing BWS-FR-Fixpack"
  }
}
```

**A mod after any of several mods:**

```json
{
  "rule": "mymod(-):eefixpack(0)|bws-fr-fixpack(0)",
  "direction": "after",
  "severity": "warning",
  "translations": {
    "en_US": "mymod patches files changed by the fixpacks"
  }
}
```

> [!NOTE]
> A dependency already implies an order (see `implicit_order`): don't add an order rule for the same pair.

---

## Install sequences

Each game file in `data/games/` lists one or more **sequences**. EET, for example, has two: a `sod` sequence
(the BG:EE + SoD part, installed first) and a `bg2ee` sequence.

### Order or rule?

They answer different needs:

- The **sequence order** is what the application uses to **sort** the selected components in one click, on the
  install order page. It is the recommended order.
- A **rule** is a **check**: it shows an error or a warning when the order (or the selection) breaks it.

A contribution can therefore touch one, the other, or both: a component placed in the sequence without any rule, or
a real constraint given as a rule and respected by the sequence.

### The `order` list

```json
"order": [
  "weidu:0",
  "bws-fr-fixpack:0",
  "eefixpack:0",
  "eet:0",
  "eet:100"
]
```

- One entry per component: `mod:component`, **in lower case**.
- Each component appears **only once** in a sequence.
- The component must exist in the mod definition.
- Insert the component at the right place; avoid moving unrelated entries, so that the change is easy to review.
- Check that the new position respects the rules of the components around it.

### Other fields of a game file

They can be changed too, **with a justification** in the pull request:

| Field | Meaning |
|---|---|
| `forced_components` | Components always selected and that cannot be unchecked |
| `allowed_mods` | If present, only these mods can be installed in the sequence |
| `blocked_mods` | Mods that cannot be installed in the sequence |
| `allowed_components` | For a mod, the only components allowed in the sequence |
| `required_files` | Files the game folder must contain |
| `lua_checks` | Values expected in the game's Lua settings |

---

## Checking your changes

The repository's checks run automatically on every pull request: they validate the JSON format, the rule
notation and that every mod and component referenced exists.

You can also run the same validation locally before opening the pull request (optional; requires Python 3.13 or
newer):

```bash
python -m pip install -r requirements.txt
python -m validation.catalogue --report var/dev/catalogue-report.json
```

The report lists the problems found, with the file and the location of each.

Testing the result in the application is also a good idea: run it, select the components concerned and look at the
install order page.

---

## Checklist

Before opening your pull request:

- [ ] The rule is in the definition of the mod it is about (`data/mods/<mod>.json`).
- [ ] No rule marked `"origin": "tp2"` or `"origin": "ini"` was edited.
- [ ] Every new rule has an `en_US` translation.
- [ ] Sequence entries are `mod:component`, in lower case, without duplicates.
- [ ] The pull request targets `main` and explains **why**, with a source.
