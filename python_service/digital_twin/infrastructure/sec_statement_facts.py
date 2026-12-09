"""Bounded inline XBRL extraction for exact SEC report corroboration."""
from decimal import Decimal
from html.parser import HTMLParser
import re

from digital_twin.modules.news_intelligence.domain.statement_period import SEC_STATEMENT_TAGS


class _InlineStatementParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.contexts, self.units, self.facts = {}, {}, []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"xbrli:context", "xbrli:unit", "ix:nonfraction"}:
            self.stack.append((tag, attrs, [], []))
        elif self.stack and tag in {"xbrli:identifier", "xbrli:startdate", "xbrli:enddate", "xbrli:instant",
                                    "xbrli:measure", "xbrldi:explicitmember", "xbrldi:typedmember", "xbrli:segment",
                                    "xbrli:scenario", "xbrli:divide", "xbrli:forever"}:
            self.stack.append((tag, attrs, [], []))

    def handle_data(self, data):
        if self.stack:
            self.stack[-1][2].append(data)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, attrs, fragments, children = self.stack.pop()
        value = "".join(fragments).strip()
        if self.stack:
            self.stack[-1][3].extend([(tag, value), *children])
        if tag == "xbrli:context":
            self.contexts[attrs.get("id")] = children
        elif tag == "xbrli:unit":
            self.units[attrs.get("id")] = children
        elif tag == "ix:nonfraction" and len(self.facts) < 25_000:
            self.facts.append((attrs, value))


def sec_statement_facts(html, cik):
    if not isinstance(html, str) or len(html) > 15_000_000 or not str(cik).isdigit():
        return []
    # Only whole-entity contexts in documents that explicitly describe
    # consolidated statements. Do not infer scope from a Company Facts flag.
    if not re.search(r"consolidated\s+(?:statements|balance\s+sheets|financial\s+statements)", html, re.I):
        return []
    parser = _InlineStatementParser()
    parser.feed(html)
    parser.close()
    result, seen = [], set()
    for attrs, text in parser.facts:
        tag = attrs.get("name", "")
        if not tag.startswith("us-gaap:") or tag.split(":", 1)[1] not in SEC_STATEMENT_TAGS or attrs.get("xsi:nil") in {"true", "1"}:
            continue
        context = parser.contexts.get(attrs.get("contextref"), [])
        parts = dict(context)
        if (any(name in parts for name in {"xbrli:segment", "xbrli:scenario", "xbrldi:explicitmember", "xbrldi:typedmember", "xbrli:forever"})
                or len(parts) != len(context)
                or parts.get("xbrli:identifier", "").lstrip("0") != str(cik).lstrip("0")):
            continue
        unit = parser.units.get(attrs.get("unitref"), [])
        if len(unit) != 1 or unit[0][0] != "xbrli:measure" or not re.fullmatch(r"iso4217:[A-Z]{3}", unit[0][1]):
            continue
        currency = unit[0][1].split(":")[1]
        start = parts.get("xbrli:startdate", "")
        end = parts.get("xbrli:instant") or parts.get("xbrli:enddate")
        number = text.replace(",", "")
        scale = attrs.get("scale", "0")
        format_name = attrs.get("format", "").split(":")[-1]
        if (format_name not in {"", "numdotdecimal", "num-dot-decimal"} or not end
                or ("xbrli:instant" in parts and (start or "xbrli:enddate" in parts))
                or ("," in text and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text))
                or not re.fullmatch(r"[+-]?\d{1,24}(?:\.\d{1,12})?", number)
                or scale not in {"-3", "-2", "-1", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "12"}
                or attrs.get("sign", "") not in {"", "-"}):
            continue
        value = float(Decimal(number).scaleb(int(scale)) * (-1 if attrs.get("sign") == "-" else 1))
        fact = (tag.split(":")[1], start, end, currency, value)
        if fact in seen:
            continue
        seen.add(fact)
        result.append({"sourceMetric": fact[0], "periodStart": start, "periodEnd": end, "currency": currency,
                       "unit": currency, "scope": "consolidated", "accountingStandard": "US-GAAP", "value": value})
        if len(result) > 600:
            return []
    return result
