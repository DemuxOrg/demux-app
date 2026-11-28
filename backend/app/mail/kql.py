"""Gmail search syntax → KQL for Microsoft Graph `$search` (Outlook mailboxes).

The agent writes one query language, Gmail's, whatever mailbox a workspace reads (the
prompts ask for simple queries: plain words joined with OR, `from:<domain>`,
`subject:`). OutlookMailbox translates them here:

- plain words, "exact phrases", `OR`, `AND`, parentheses: kept (KQL has them too);
- `{a b}` (Gmail's OR group): `(a OR b)`;
- `from:` `to:` `cc:` `bcc:` `subject:`: kept; `filename:x` → `attachment:x`;
- `field:(a b)`: the field applied to each word, `(field:a field:b)`;
- dates (`after:`, `before:`, `newer_than:`, `older_than:`): dropped, the mailbox
  applies the date window itself;
- labels, folders, `is:`, `has:`, sizes, and negated terms (`-word`): dropped. Dropping
  only ever broadens a search, and missing relevant mail is worse than reading a little
  more;
- an unknown `word:value` (a URL, a time like 10:30) becomes a quoted phrase.

An empty result means "every message" (the caller lists recent mail instead).
`search_param` wraps a KQL string for the `$search` query parameter.
"""

import re

KEPT_FIELDS = {"from", "to", "cc", "bcc", "subject"}
RENAMED_FIELDS = {"filename": "attachment"}
DROPPED_FIELDS = {
    "after",
    "before",
    "newer",
    "older",
    "newer_than",
    "older_than",
    "in",
    "label",
    "category",
    "is",
    "has",
    "list",
    "deliveredto",
    "larger",
    "smaller",
    "size",
    "rfc822msgid",
    "around",
}
OPERATORS = {"OR", "AND"}

# One Gmail token: a bracket, or an optionally negated, optionally fielded word/phrase.
_TOKEN = re.compile(
    r"""
    (?P<bracket>[(){}])
  | (?P<neg>[-+]?)
    (?:(?P<field>[A-Za-z_]+):(?=[^\s]))?
    (?P<value>"[^"]*"?|[^\s(){}"]+|(?=\())
    """,
    re.VERBOSE,
)


def _term(neg: str, field: str | None, value: str) -> str | None:
    """One translated term, or None when it is dropped."""
    if neg == "-":
        return None
    if value.startswith('"'):
        value = value if value.endswith('"') and len(value) > 1 else value + '"'
        if value == '""':
            return None
    if field is None:
        if not value.startswith('"') and ":" in value:  # "subject:" alone, 10:30, a URL
            if value.endswith(":"):
                return None
            return f'"{value}"'
        return value
    name = field.lower()
    if name in KEPT_FIELDS:
        if value.lower() == "me":  # Gmail's "the user" has no KQL equivalent
            return None
        return f"{name}:{value}"
    if name in RENAMED_FIELDS:
        return f"{RENAMED_FIELDS[name]}:{value}"
    if name in DROPPED_FIELDS:
        return None
    raw = f"{field}:{value}".replace('"', "")
    return f'"{raw}"'


def _tidy(out: list[str]) -> list[str]:
    """Drop operators left dangling and groups left empty by dropped terms."""
    # Unbalanced brackets (a malformed query): drop the strays rather than fail.
    depth, balanced = 0, []
    for tok in out:
        if tok == "(":
            depth += 1
        elif tok == ")":
            if depth == 0:
                continue
            depth -= 1
        balanced.append(tok)
    out = balanced + [")"] * depth
    changed = True
    while changed:
        changed = False
        tidy: list[str] = []
        for tok in out:
            prev = tidy[-1] if tidy else None
            if tok in OPERATORS and (prev is None or prev in OPERATORS or prev == "("):
                changed = True
                continue
            if tok == ")" and prev in OPERATORS:
                tidy.pop()
                changed = True
            if tok == ")" and tidy and tidy[-1] == "(":
                tidy.pop()
                changed = True
                continue
            tidy.append(tok)
        while tidy and tidy[-1] in OPERATORS:
            tidy.pop()
            changed = True
        out = tidy
    return out


def to_kql(query: str) -> str:
    out: list[str] = []
    # One frame per open bracket: (is a {} group, field applied to its words).
    stack: list[tuple[bool, str | None]] = []
    pending_field: str | None = None
    for m in _TOKEN.finditer(query):
        bracket = m.group("bracket")
        in_brace = bool(stack) and stack[-1][0]
        if bracket in ("(", "{"):
            if in_brace and out and out[-1] not in ("(", *OPERATORS):
                out.append("OR")
            stack.append((bracket == "{", pending_field or (stack[-1][1] if stack else None)))
            pending_field = None
            out.append("(")
            continue
        if bracket in (")", "}"):
            if stack:
                stack.pop()
                out.append(")")
            continue
        neg, field, value = m.group("neg"), m.group("field"), m.group("value")
        if not value:  # `field:(` — the field applies to the group that follows
            pending_field = None if neg == "-" else field
            if neg == "-":  # a negated group: skip it entirely
                pending_field = "__drop__"
            continue
        pending_field = None
        if field is None and neg == "" and value in OPERATORS:
            out.append(value)
            continue
        group_field = stack[-1][1] if stack else None
        if group_field == "__drop__":
            continue
        term = _term(neg, field or group_field, value)
        if term is None:
            continue
        if in_brace and out and out[-1] not in ("(", *OPERATORS):
            out.append("OR")
        out.append(term)
    return " ".join(_tidy(out)).replace("( ", "(").replace(" )", ")")


def search_param(kql: str) -> str:
    """The `$search` value: the whole clause in double quotes, `"` and `\\` escaped."""
    return '"' + kql.replace("\\", "\\\\").replace('"', '\\"') + '"'
