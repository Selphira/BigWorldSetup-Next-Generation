"""Package information of a WordPress Download Manager (WPDM) page.

Weasel Mods serves each mod from a WPDM package page. Only the package
information widget is read: its fields are labelled ("Version", "Last
Updated"...) and their order varies, and a version number found elsewhere in
the page would mean nothing. The real archive link of the download button is
in its ``data-downloadurl`` attribute, its ``href`` being "#".
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser

PACKAGE_INFO_CLASS = "widget_packageinfo"
FIELD_CLASS = "media-body"
DOWNLOAD_LINK_CLASS = "wpdm-download-link"
DOWNLOAD_URL_ATTRIBUTE = "data-downloadurl"
VERSION_LABEL = "Version"
LAST_UPDATED_LABEL = "Last Updated"


@dataclass(frozen=True, slots=True)
class WpdmPackagePage:
    """What the package information widget of a WPDM page announces.

    Attributes:
        has_package_info: Whether the widget was found at all
        fields: Widget fields, label → value as displayed
        download_urls: Archive links of the widget's download buttons
    """

    has_package_info: bool
    fields: dict[str, str]
    download_urls: tuple[str, ...]

    @classmethod
    def parse(cls, html: str) -> WpdmPackagePage:
        """Read the package information widget of a page."""
        parser = _PackageInfoParser()
        parser.feed(html)
        parser.close()
        return cls(parser.found, dict(parser.fields), tuple(parser.download_urls))

    @property
    def version(self) -> str | None:
        return self.fields.get(VERSION_LABEL) or None

    @property
    def last_updated(self) -> str | None:
        return self.fields.get(LAST_UPDATED_LABEL) or None


class _PackageInfoParser(HTMLParser):
    """Collect the labelled fields and download links of the package information widget.

    A field is a ``.media-body`` element: its ``<strong>`` text is the label,
    the text that follows is the value.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found = False
        self.fields: dict[str, str] = {}
        self.download_urls: list[str] = []

        self._widget_depth = 0  # nesting of <section> inside the widget, 0: outside
        self._field_depth = 0  # nesting of <div> inside a field, 0: outside
        self._in_label = False
        self._label: list[str] = []
        self._value: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = (dict(attrs).get("class") or "").split()
        if tag == "section":
            if self._widget_depth:
                self._widget_depth += 1
            elif PACKAGE_INFO_CLASS in classes:
                self.found = True
                self._widget_depth = 1
            return

        if not self._widget_depth:
            return

        if tag == "div":
            if self._field_depth:
                self._field_depth += 1
            elif FIELD_CLASS in classes:
                self._field_depth = 1
                self._label, self._value = [], []
        elif tag == "strong" and self._field_depth:
            self._in_label = True
        elif (
            tag == "a"
            and DOWNLOAD_LINK_CLASS in classes
            and (url := dict(attrs).get(DOWNLOAD_URL_ATTRIBUTE))
        ):
            self.download_urls.append(url.strip())

    def handle_endtag(self, tag: str) -> None:
        if not self._widget_depth:
            return

        if tag == "section":
            self._widget_depth -= 1
        elif tag == "strong":
            self._in_label = False
        elif tag == "div" and self._field_depth:
            self._field_depth -= 1
            if not self._field_depth:
                self._end_field()

    def handle_data(self, data: str) -> None:
        if self._field_depth:
            (self._label if self._in_label else self._value).append(data)

    def _end_field(self) -> None:
        label = " ".join("".join(self._label).split())
        if label:
            self.fields.setdefault(label, " ".join("".join(self._value).split()))
