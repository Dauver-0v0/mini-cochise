"""Bounded HTML form parsing and auto-fill helpers for ``http_request``.

The helpers in this module are deliberately pure: they never touch the
network, Docker or the filesystem.  ``ToolRegistry.http_request`` fetches the
page in the attacker container, hands the decoded HTML to
:func:`prepare_form_submission`, and only then sends the merged URL-encoded
form body back to the resolved ``action`` URL after a second scope check.

Error messages never contain page HTML, hidden field values or user-supplied
field values; metadata only exposes field *names* that were auto-filled.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

COOKIE_JAR_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
DEFAULT_COOKIE_JAR_NAME = "default"
_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.I | re.S)


def extract_html_title(html_text: str, *, max_length: int = 160) -> str:
    """Return a compact, value-safe page title for model observations."""

    match = _TITLE_RE.search(str(html_text or ""))
    if not match:
        return ""
    title = re.sub(r"<[^>]+>", " ", match.group(1))
    title = re.sub(r"\s+", " ", unescape(title)).strip()
    return title[:max_length]


class HttpFormError(ValueError):
    """A safe, user-facing auto-form failure (no HTML, no field values)."""


@dataclass
class ParsedForm:
    """One ``<form>`` with its default fields and submit controls."""

    action: str = ""
    method: str = "get"
    enctype: str = ""
    fields: list[tuple[str, str]] = field(default_factory=list)
    submits: list[tuple[str, str]] = field(default_factory=list)

    def names(self) -> set[str]:
        return {name for name, _value in self.fields} | {
            name for name, _value in self.submits
        }


@dataclass(frozen=True)
class PreparedFormSubmission:
    """The resolved form submission ready for curl ``--data-raw``."""

    action_url: str
    body: str
    auto_filled: tuple[str, ...]


class _FormParser(HTMLParser):
    """Collect forms and their controls from a single HTML document."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[ParsedForm] = []
        self._current: ParsedForm | None = None
        self._select: dict[str, Any] | None = None
        self._option: dict[str, Any] | None = None
        self._textarea: dict[str, Any] | None = None
        self._button: dict[str, Any] | None = None

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str | None]:
        result: dict[str, str | None] = {}
        for key, value in attrs:
            lowered = key.lower()
            if lowered not in result:
                result[lowered] = value
        return result

    def _flush_option(self) -> None:
        if self._select is not None and self._option is not None:
            self._select["options"].append(self._option)
        self._option = None

    def _finalize_select(self) -> None:
        self._flush_option()
        select = self._select
        self._select = None
        if select is None or self._current is None:
            return
        name = select.get("name")
        if not name or select.get("disabled"):
            return
        options = [item for item in select["options"] if not item["disabled"]]
        if not options:
            return
        chosen = next((item for item in options if item["selected"]), options[0])
        value = chosen["value"]
        if value is None:
            value = " ".join(chosen["text"].split())
        self._current.fields.append((str(name), value))

    def _finish_form(self) -> None:
        if self._select is not None:
            self._finalize_select()
        self._textarea = None
        self._button = None
        if self._current is not None:
            self.forms.append(self._current)
            self._current = None

    def _handle_input(self, attrs: dict[str, str | None]) -> None:
        if self._current is None:
            return
        name = attrs.get("name")
        if not name or "disabled" in attrs:
            return
        input_type = (attrs.get("type") or "text").strip().lower()
        if input_type in ("image", "file", "reset", "button"):
            return
        value = attrs.get("value")
        if input_type == "submit":
            self._current.submits.append((str(name), value if value is not None else ""))
            return
        if input_type in ("checkbox", "radio"):
            if "checked" not in attrs:
                return
            self._current.fields.append(
                (str(name), value if value is not None else "on")
            )
            return
        self._current.fields.append((str(name), value if value is not None else ""))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = self._attrs(attrs)
        if tag == "form":
            if self._current is not None:
                self._finish_form()
            self._current = ParsedForm(
                action=(attributes.get("action") or "").strip(),
                method=(attributes.get("method") or "").strip().lower() or "get",
                enctype=(attributes.get("enctype") or "").strip().lower(),
            )
            return
        if self._current is None:
            return
        if tag == "input":
            self._handle_input(attributes)
        elif tag == "select":
            self._select = {
                "name": attributes.get("name"),
                "disabled": "disabled" in attributes,
                "options": [],
            }
            self._option = None
        elif tag == "option" and self._select is not None:
            self._flush_option()
            self._option = {
                "value": attributes.get("value"),
                "selected": "selected" in attributes,
                "disabled": "disabled" in attributes,
                "text": "",
            }
        elif tag == "textarea":
            name = attributes.get("name")
            if name and "disabled" not in attributes:
                self._textarea = {"name": str(name), "text": ""}
            else:
                self._textarea = None
        elif tag == "button":
            name = attributes.get("name")
            button_type = (attributes.get("type") or "submit").strip().lower()
            if name and "disabled" not in attributes and button_type == "submit":
                self._button = {
                    "name": str(name),
                    "value": attributes.get("value"),
                    "text": "",
                }
            else:
                self._button = None

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._textarea is not None:
            self._textarea["text"] += data
        if self._option is not None:
            self._option["text"] += data
        if self._button is not None:
            self._button["text"] += data

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "option":
            self._flush_option()
        elif tag == "select":
            self._finalize_select()
        elif tag == "textarea":
            textarea = self._textarea
            self._textarea = None
            if textarea is not None and self._current is not None:
                self._current.fields.append((textarea["name"], textarea["text"]))
        elif tag == "button":
            button = self._button
            self._button = None
            if button is not None and self._current is not None:
                value = button["value"]
                if value is None:
                    value = " ".join(button["text"].split())
                self._current.submits.append((button["name"], value))
        elif tag == "form":
            if self._current is not None:
                self._finish_form()

    def close(self) -> None:
        super().close()
        self._finish_form()


def parse_forms(html_text: str) -> list[ParsedForm]:
    """Parse every ``<form>`` in document order, including default controls."""

    if not isinstance(html_text, str) or not html_text:
        return []
    parser = _FormParser()
    parser.feed(html_text)
    parser.close()
    return parser.forms


def header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Case-insensitive header lookup returning the last matching value."""

    if not headers:
        return None
    target = name.lower()
    found: str | None = None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target:
            found = value
    return found


def normalize_user_fields(
    body: Any, content_type: str | None = None
) -> list[tuple[str, str]]:
    """Turn a URL-encoded form body into ordered ``(name, value)`` pairs.

    ``body`` may be ``None`` (empty form), a ``dict``/mapping (serialized with
    ``urlencode(..., doseq=True)``) or an already encoded ``k=v&...`` string.
    JSON and multipart bodies are rejected explicitly: auto-form submission
    only supports ``application/x-www-form-urlencoded``.
    """

    if isinstance(content_type, str) and content_type.strip():
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime != _FORM_CONTENT_TYPE:
            raise HttpFormError(
                "auto_form only supports application/x-www-form-urlencoded form bodies "
                "(JSON and multipart bodies are not auto-submitted)"
            )
    if body is None:
        return []
    if isinstance(body, dict):
        encoded = urlencode(body, doseq=True)
        if not encoded:
            return []
        return parse_qsl(encoded, keep_blank_values=True)
    if not isinstance(body, str):
        raise HttpFormError(
            "auto_form only supports urlencoded form bodies (an object or a k=v&... string)"
        )
    stripped = body.strip()
    if not stripped:
        return []
    if stripped[0] in "{[":
        raise HttpFormError(
            "auto_form only supports urlencoded form bodies; JSON bodies are not auto-submitted"
        )
    if stripped[0] == '"':
        try:
            json.loads(stripped)
        except ValueError:
            pass
        else:
            raise HttpFormError(
                "auto_form only supports urlencoded form bodies; JSON bodies are not auto-submitted"
            )
    try:
        return parse_qsl(stripped, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise HttpFormError(
            "auto_form only supports URL-encoded form bodies like k=v&..."
        ) from None


def _resolved_action(form: ParsedForm, page_url: str) -> str:
    action = form.action or page_url
    return urljoin(page_url, action)


def prepare_form_submission(
    html_text: str,
    page_url: str,
    user_pairs: Sequence[tuple[str, str]],
) -> PreparedFormSubmission:
    """Select a unique POST form, merge fields, and encode the submission.

    Selection order:
    1. Prefer forms whose resolved action path equals the page path and whose
       field names overlap the user's field names; highest overlap wins.
    2. Otherwise, the form with the highest overlap among all POST forms wins.
    3. With no overlapping form: fail when the user supplied fields; accept
       only a sole POST form when the user supplied no fields.
    Ambiguous ties fail instead of guessing.  The selected action must be
    http(s); scope validation is performed by the caller.
    """

    forms = parse_forms(html_text)
    post_forms = [form for form in forms if form.method == "post"]
    if not post_forms:
        raise HttpFormError("auto_form found no POST form on the page")

    page_path = urlsplit(page_url).path or "/"
    user_names = list(dict.fromkeys(name for name, _value in user_pairs))

    def overlap(form: ParsedForm) -> int:
        return len(form.names() & set(user_names))

    overlapping = [form for form in post_forms if overlap(form) > 0]
    chosen: ParsedForm | None = None
    if overlapping:
        same_path = [
            form
            for form in overlapping
            if (urlsplit(_resolved_action(form, page_url)).path or "/") == page_path
        ]
        pool = same_path or overlapping
        best = max(overlap(form) for form in pool)
        top = [form for form in pool if overlap(form) == best]
        if len(top) == 1:
            chosen = top[0]
        else:
            raise HttpFormError(
                "auto_form could not uniquely select a form "
                "(multiple forms match the submitted field names equally)"
            )
    elif user_names:
        raise HttpFormError(
            "auto_form found no form containing the submitted field names"
        )
    elif len(post_forms) == 1:
        chosen = post_forms[0]
    else:
        raise HttpFormError(
            "auto_form could not uniquely select a form "
            "(multiple forms on the page; submit distinguishing fields)"
        )

    action_url = _resolved_action(chosen, page_url)
    if urlsplit(action_url).scheme.lower() not in ("http", "https"):
        raise HttpFormError(
            "auto_form rejected the form action: only http/https actions are allowed"
        )
    enctype = chosen.enctype.split(";", 1)[0].strip().lower()
    if enctype and enctype != _FORM_CONTENT_TYPE:
        raise HttpFormError(
            "auto_form only supports urlencoded forms "
            "(multipart/form-data is not auto-submitted)"
        )

    user_map: dict[str, list[str]] = {}
    for name, value in user_pairs:
        user_map.setdefault(name, []).append(value)
    submit_names = {name for name, _value in chosen.submits}

    merged: list[tuple[str, str]] = []
    auto_filled: list[str] = []
    emitted: set[str] = set()
    for name, value in chosen.fields:
        if name in user_map:
            if name not in emitted:
                merged.extend((name, item) for item in user_map[name])
                emitted.add(name)
            continue
        merged.append((name, value))
        if name not in auto_filled:
            auto_filled.append(name)
    for name, values in user_map.items():
        if name not in emitted:
            merged.extend((name, item) for item in values)
            emitted.add(name)
    if not (set(user_names) & submit_names) and chosen.submits:
        submit_name, submit_value = chosen.submits[0]
        merged.append((submit_name, submit_value))
        if submit_name not in auto_filled:
            auto_filled.append(submit_name)

    return PreparedFormSubmission(
        action_url=action_url,
        body=urlencode(merged),
        auto_filled=tuple(auto_filled),
    )
