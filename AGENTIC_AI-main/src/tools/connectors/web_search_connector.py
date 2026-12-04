"""
Web Search Connector, registered under tool name "web_search".

Uses DuckDuckGo Instant Answer JSON API + lightweight HTML fallback without
requiring paid API keys, returning structured citations.
"""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus

import requests

from src.tools.base_tool import BaseTool, ToolSchema


class WebSearchConnector(BaseTool):
    name = "web_search"
    schema = ToolSchema(
        input_fields=["query", "max_results"],
        output_fields=["results", "query", "confirmation"],
    )

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ValueError("web_search requires a non-empty 'query'.")
        max_results = min(max(int(args.get("max_results") or 5), 1), 10)

        results: List[Dict[str, str]] = []
        try:
            resp = requests.get(
                f"https://api.duckduckgo.com/?q={quote_plus(query)}&format=json&no_html=1&skip_disambig=1",
                headers={"User-Agent": "AGEN-X-WebSearch/1.0"},
                timeout=8.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("AbstractText"):
                    results.append(
                        {
                            "title": data.get("Heading") or query,
                            "url": data.get("AbstractURL") or "",
                            "snippet": data["AbstractText"],
                        }
                    )
                for topic in data.get("RelatedTopics") or []:
                    if isinstance(topic, dict) and topic.get("Text") and topic.get("FirstURL"):
                        results.append(
                            {
                                "title": topic["Text"].split(" - ")[0][:80],
                                "url": topic["FirstURL"],
                                "snippet": topic["Text"],
                            }
                        )
                    if len(results) >= max_results:
                        break
        except Exception as exc:
            return {
                "query": query,
                "results": [],
                "status": "offline_or_unreachable",
                "confirmation": f"Web search could not reach external engine: {exc}",
            }

        if not results:
            # Lightweight HTML fallback
            try:
                html_resp = requests.get(
                    f"https://html.duckduckgo.com/html/?q={quote_plus(query)}",
                    headers={"User-Agent": "Mozilla/5.0 AGEN-X/1.0"},
                    timeout=8.0,
                )
                if html_resp.status_code == 200:
                    links = re.findall(
                        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                        html_resp.text,
                        re.IGNORECASE | re.DOTALL,
                    )
                    for href, title_html in links[:max_results]:
                        clean_title = html.unescape(re.sub(r"<[^>]+>", "", title_html)).strip()
                        results.append({"title": clean_title, "url": href, "snippet": clean_title})
            except Exception:
                pass

        return {
            "query": query,
            "results": results[:max_results],
            "confirmation": f"Found {len(results[:max_results])} web result(s) for '{query}'.",
        }
