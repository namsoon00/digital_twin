"""Parse one publisher page in a child process that the collector can stop."""

import json
import resource
import sys

from .news_sources import NewsSourceGateway, article_metadata_from_html, extract_article_text


def main() -> None:
    soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_CPU)
    if soft_limit == resource.RLIM_INFINITY or soft_limit > 1:
        resource.setrlimit(resource.RLIMIT_CPU, (1, hard_limit))
    request = json.load(sys.stdin.buffer)
    page = request["html"]
    if request["googleInterstitial"]:
        result = {"requestForm": NewsSourceGateway.google_news_garturl_payload(page).decode("ascii")}
    else:
        result = article_metadata_from_html(page, request["url"])
        result["text"] = extract_article_text(page)
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
