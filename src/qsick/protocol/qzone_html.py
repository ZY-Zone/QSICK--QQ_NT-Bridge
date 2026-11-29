"""Read the post body out of one Qzone feed's HTML fragment.

`feeds3_html_more` returns each feed as a rendered HTML fragment, not as data: the text lives inside
`.f-single-content`, and the same fragment also contains the comment list, which is *not* part of the
post. So a caller cannot just strip tags -- it has to know which subtrees to skip.

The selector rules mirror what SnowLuma does with `htmlparser2`, which is itself the shape Qzone's own
pages rely on: skip `.mod-comments`, `.comments-list`, `.f-item-passive`, `.f-ct-video`, and any node
carrying `data-cmd="qz_toggle"` (the "展开全文" button) or `load_img` (its placeholder).

Nothing here executes anything: :class:`_Tree` is built with :mod:`html.parser` from the standard
library, which produces text and attributes only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any

#: Subtrees that render *other* things: the comment list and the passive/video variants.
_SKIP_CLASSES = frozenset({"mod-comments", "comments-list", "f-item-passive", "f-ct-video"})
#: Nodes whose text is chrome rather than content.
_SKIP_MARKS = frozenset({"qz_toggle"})
#: Blocks that should read as line breaks. `br` is handled on its own: wrapping it would produce two.
_BLOCK_TAGS = frozenset({"div", "p", "li"})
_VOID_TAGS = frozenset({"br", "img", "hr", "input", "meta", "link", "source", "area", "base", "col",
                        "embed", "param", "track", "wbr"})


@dataclass(slots=True)
class _Node:
    tag: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Any] = field(default_factory=list)  # _Node or str

    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()


class _Tree(HTMLParser):
    """Builds just enough of a tree to pick subtrees and read their text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node(tag="#root")
        self.stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag=tag, attrs={key: (value or "") for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag=tag, attrs={key: (value or "") for key, value in attrs})
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        # Close the nearest matching open element; tolerate stray end tags.
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def _walk(node: _Node):
    for child in node.children:
        if isinstance(child, _Node):
            yield child


def _find_first(node: _Node, class_name: str) -> _Node | None:
    for child in _walk(node):
        if class_name in child.classes():
            return child
        found = _find_first(child, class_name)
        if found is not None:
            return found
    return None


def _skipped(node: _Node) -> bool:
    if _SKIP_CLASSES & set(node.classes()):
        return True
    if (node.attrs.get("data-cmd") or "") in _SKIP_MARKS:
        return True
    return "load_img" in node.classes()


def _text_of(node: _Node, *, whole: bool = False) -> str:
    """Text of a subtree, with block boundaries as newlines and skipped subtrees left out.

    `whole` disables the skip rules: it is used for the content container itself, whose own class
    could otherwise match a skip class (it does not today, but the caller should not depend on it).
    """
    pieces: list[str] = []

    def visit(current: _Node) -> None:
        for child in current.children:
            if isinstance(child, str):
                pieces.append(re.sub(r"\s+", " ", child))
                continue
            if not whole and _skipped(child):
                continue
            if child.tag == "img":
                pieces.append(child.attrs.get("alt") or "")
                continue
            if child.tag == "br":
                pieces.append("\n")
                continue
            if child.tag in _BLOCK_TAGS:
                pieces.append("\n")
                visit(child)
                pieces.append("\n")
                continue
            visit(child)

    visit(node)
    text = "".join(pieces)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _images_of(node: _Node) -> list[str]:
    found: list[str] = []
    for child in _walk(node):
        if _skipped(child):
            continue
        if child.tag == "img":
            source = (child.attrs.get("src") or child.attrs.get("data-src")
                      or child.attrs.get("_src") or "")
            if source and source not in found:
                found.append(source)
        found.extend(_images_of(child))
    return found


def parse_feed_html(html: str) -> dict[str, Any]:
    """`{tid, content, images, content_complete}` for one feed fragment.

    `content_complete` is False when the fragment carries the "展开全文" control, i.e. the visible
    text is a truncation -- the same signal SnowLuma exposes, and the reason a caller may want to
    re-read the feed in detail before trusting the body.
    """
    tree = _Tree()
    tree.feed(html or "")
    tree.close()
    root = tree.root

    container = (_find_first(root, "f-single-content")
                 or _find_first(root, "f-ct-txtimg")
                 or _find_first(root, "txt-box")
                 or root)
    box = _find_first(container, "txt-box") or container
    content = unescape(_text_of(box))

    # `tid` is embedded in the item id: `feed_<uin>_<appid>_<n>_<abstime>_...`, but the fragment is
    # per feed, so the data-key attribute is the reliable place to read it from.
    tid = ""
    complete = True

    def scan(node: _Node) -> None:
        nonlocal tid, complete
        for child in _walk(node):
            if not tid:
                key = child.attrs.get("data-key") or child.attrs.get("data-tid")
                if key:
                    tid = key
            if (child.attrs.get("data-cmd") or "") == "qz_toggle":
                complete = False
            scan(child)

    scan(root)

    return {
        "tid": tid,
        "content": content,
        "content_complete": complete,
        "images": _images_of(container),
    }
