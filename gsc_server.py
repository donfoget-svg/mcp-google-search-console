from typing import Dict
import json
import math
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from googleapiclient.errors import HttpError

# MCP
from mcp.server.fastmcp import FastMCP

# Auth — src/auth.py 모듈 사용
from src.auth import get_gsc_service

mcp = FastMCP("gsc-server")


# ---------------------------------------------------------------------------
# 공통 유틸리티
# ---------------------------------------------------------------------------

def _handle_http_error(e: HttpError) -> str:
    """HttpError를 사람이 읽기 좋은 문자열로 변환하는 공통 핸들러."""
    try:
        error_content = json.loads(e.content.decode("utf-8"))
        error_details = error_content.get("error", {})
        error_code = e.resp.status
        error_message = error_details.get("message", str(e))
        error_reason = error_details.get("errors", [{}])[0].get("reason", "")
    except Exception:
        return f"HTTP Error {e.resp.status}: {str(e)}"

    messages = {
        400: {
            "invalidParameter": "Invalid parameter or URL format. Please check your input.",
            None: f"Bad request: {error_message}",
        },
        401: "Unauthorized. Please check your credentials.",
        403: {
            "forbidden": "Permission denied. You don't have access to this resource.",
            "quotaExceeded": "API quota exceeded. Please try again later.",
            None: f"Permission denied: {error_message}",
        },
        404: "Resource not found.",
        409: "Resource already exists.",
        429: "Too many requests. Please try again later.",
        500: "Internal server error from Google Search Console API. Please try again later.",
        503: "Service unavailable. Google Search Console API is currently down.",
    }

    msg = messages.get(error_code)
    if isinstance(msg, dict):
        return msg.get(error_reason) or msg.get(None) or f"Error (HTTP {error_code}): {error_message}"
    if msg:
        return msg
    return f"Error (HTTP {error_code}): {error_message}"


def _fmt_date(iso_str: str) -> str:
    """ISO 날짜 문자열을 'YYYY-MM-DD HH:MM' 형식으로 변환."""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso_str


# ---------------------------------------------------------------------------
# Phase 1 — 속성 관리
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_properties() -> str:
    """Search Console 속성(사이트) 목록을 반환합니다."""
    try:
        service = get_gsc_service()
        site_list = service.sites().list().execute()
        sites = site_list.get("siteEntry", [])

        if not sites:
            return "No Search Console properties found."

        lines = []
        for site in sites:
            site_url = site.get("siteUrl", "Unknown")
            permission = site.get("permissionLevel", "Unknown permission")
            lines.append(f"- {site_url} ({permission})")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving properties: {str(e)}"


@mcp.tool()
async def add_site(site_url: str) -> str:
    """
    Search Console에 사이트를 추가합니다.

    Args:
        site_url: 추가할 사이트 URL (예: https://example.com 또는 sc-domain:example.com)
    """
    try:
        service = get_gsc_service()
        response = service.sites().add(siteUrl=site_url).execute()

        lines = [f"Site {site_url} has been added to Search Console."]
        if "permissionLevel" in response:
            lines.append(f"Permission level: {response['permissionLevel']}")
        return "\n".join(lines)
    except HttpError as e:
        if e.resp.status == 409:
            return f"Site {site_url} is already added to Search Console."
        return f"Error adding site: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error adding site: {str(e)}"


@mcp.tool()
async def delete_site(site_url: str) -> str:
    """
    Search Console에서 사이트를 제거합니다.

    Args:
        site_url: 제거할 사이트 URL (예: https://example.com 또는 sc-domain:example.com)
    """
    try:
        service = get_gsc_service()
        service.sites().delete(siteUrl=site_url).execute()
        return f"Site {site_url} has been removed from Search Console."
    except HttpError as e:
        if e.resp.status == 404:
            return f"Site {site_url} was not found in Search Console."
        return f"Error removing site: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error removing site: {str(e)}"


@mcp.tool()
async def get_site_details(site_url: str) -> str:
    """
    특정 Search Console 속성의 상세 정보를 반환합니다.

    Args:
        site_url: 조회할 사이트 URL (정확한 일치 필요)
    """
    try:
        service = get_gsc_service()
        site_info = service.sites().get(siteUrl=site_url).execute()

        lines = [f"Site details for {site_url}:", "-" * 50]
        lines.append(f"Permission level: {site_info.get('permissionLevel', 'Unknown')}")

        if "siteVerificationInfo" in site_info:
            v = site_info["siteVerificationInfo"]
            lines.append(f"Verification state: {v.get('verificationState', 'Unknown')}")
            if "verifiedUser" in v:
                lines.append(f"Verified by: {v['verifiedUser']}")
            if "verificationMethod" in v:
                lines.append(f"Verification method: {v['verificationMethod']}")

        if "ownershipInfo" in site_info:
            o = site_info["ownershipInfo"]
            lines.append("\nOwnership Information:")
            lines.append(f"Owner: {o.get('owner', 'Unknown')}")
            if "verificationMethod" in o:
                lines.append(f"Ownership verification: {o['verificationMethod']}")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving site details: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 2 — 검색 분석 (API 고도화 반영)
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_search_analytics(
    site_url: str,
    days: int = 28,
    dimensions: str = "query",
) -> str:
    """
    특정 속성의 검색 분석 데이터를 조회합니다.

    Args:
        site_url: Search Console 속성 URL
        days: 조회 기간 (기본: 28일)
        dimensions: 그룹 기준, 쉼표 구분 (query, page, device, country, date, searchAppearance)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)
        dimension_list = [d.strip() for d in dimensions.split(",")]

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": dimension_list,
            "rowLimit": 20,
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No search analytics data found for {site_url} in the last {days} days."

        lines = [f"Search analytics for {site_url} (last {days} days):", "-" * 80]
        header = [d.capitalize() for d in dimension_list] + ["Clicks", "Impressions", "CTR", "Position"]
        lines.append(" | ".join(header))
        lines.append("-" * 80)

        for row in response.get("rows", []):
            data = [v[:100] for v in row.get("keys", [])]
            data += [
                str(row.get("clicks", 0)),
                str(row.get("impressions", 0)),
                f"{row.get('ctr', 0) * 100:.2f}%",
                f"{row.get('position', 0):.1f}",
            ]
            lines.append(" | ".join(data))

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving search analytics: {str(e)}"


@mcp.tool()
async def get_advanced_search_analytics(
    site_url: str,
    start_date: str = None,
    end_date: str = None,
    dimensions: str = "query",
    search_type: str = "web",
    row_limit: int = 1000,
    start_row: int = 0,
    sort_by: str = "clicks",
    sort_direction: str = "descending",
    filter_dimension: str = None,
    filter_operator: str = "contains",
    filter_expression: str = None,
    data_state: str = "final",
    aggregation_type: str = "auto",
) -> str:
    """
    정렬·필터·페이지네이션을 지원하는 고급 검색 분석 조회입니다.

    Args:
        site_url: Search Console 속성 URL
        start_date: 시작일 (YYYY-MM-DD, 기본: 28일 전)
        end_date: 종료일 (YYYY-MM-DD, 기본: 오늘)
        dimensions: 그룹 기준, 쉼표 구분 (query, page, device, country, date, searchAppearance)
                    * searchAppearance는 단독 또는 date와만 조합 가능
        search_type: 검색 유형 (web, image, video, news, discover, googleNews)
        row_limit: 반환 행 수 (최대 25000)
        start_row: 페이지네이션 시작 행
        sort_by: 정렬 기준 (clicks, impressions, ctr, position)
        sort_direction: 정렬 방향 (ascending, descending)
        filter_dimension: 필터 차원 (query, page, country, device)
        filter_operator: 필터 연산자 (contains, equals, notContains, notEquals)
        filter_expression: 필터 값
        data_state: 데이터 신선도 (final, all, hourly_all)
                    - final: 확정 데이터만 (기본)
                    - all: 최신 미확정 데이터 포함
                    - hourly_all: 시간별 데이터 (당일 실시간)
        aggregation_type: 집계 방식 (auto, byPage, byProperty, byNewsShowcasePanel)
    """
    try:
        service = get_gsc_service()

        if not end_date:
            end_date = datetime.now().date().strftime("%Y-%m-%d")
        if not start_date:
            start_date = (datetime.now().date() - timedelta(days=28)).strftime("%Y-%m-%d")

        dimension_list = [d.strip() for d in dimensions.split(",")]

        # searchAppearance 조합 검증
        if "searchAppearance" in dimension_list and len(dimension_list) > 1:
            non_date = [d for d in dimension_list if d != "date"]
            if len(non_date) > 1 or (len(non_date) == 1 and non_date[0] != "searchAppearance"):
                return (
                    "Error: 'searchAppearance' can only be used alone or combined with 'date'. "
                    "Please remove other dimensions."
                )

        request = {
            "startDate": start_date,
            "endDate": end_date,
            "dimensions": dimension_list,
            "rowLimit": min(row_limit, 25000),
            "startRow": start_row,
            "type": search_type.lower(),          # searchType(deprecated) → type
            "dataState": data_state,
            "aggregationType": aggregation_type,
        }

        metric_map = {
            "clicks": "CLICK_COUNT",
            "impressions": "IMPRESSION_COUNT",
            "ctr": "CTR",
            "position": "POSITION",
        }
        if sort_by in metric_map:
            request["orderBy"] = [{"metric": metric_map[sort_by], "direction": sort_direction.lower()}]

        if filter_dimension and filter_expression:
            request["dimensionFilterGroups"] = [{
                "filters": [{
                    "dimension": filter_dimension,
                    "operator": filter_operator,
                    "expression": filter_expression,
                }]
            }]

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            filter_info = f" | Filter: {filter_dimension} {filter_operator} '{filter_expression}'" if filter_dimension else ""
            return (
                f"No data found for {site_url}.\n"
                f"Date: {start_date} ~ {end_date} | Type: {search_type} | "
                f"Dimensions: {dimensions}{filter_info}"
            )

        lines = [
            f"Search analytics for {site_url}:",
            f"Date: {start_date} ~ {end_date} | Type: {search_type} | "
            f"DataState: {data_state} | Aggregation: {aggregation_type}",
        ]
        if filter_dimension:
            lines.append(f"Filter: {filter_dimension} {filter_operator} '{filter_expression}'")
        lines.append(
            f"Rows {start_row + 1}–{start_row + len(response.get('rows', []))} "
            f"(sorted by {sort_by} {sort_direction})"
        )
        lines.append("\n" + "-" * 80)

        header = [d.capitalize() for d in dimension_list] + ["Clicks", "Impressions", "CTR", "Position"]
        lines.append(" | ".join(header))
        lines.append("-" * 80)

        for row in response.get("rows", []):
            data = [v[:100] for v in row.get("keys", [])]
            data += [
                str(row.get("clicks", 0)),
                str(row.get("impressions", 0)),
                f"{row.get('ctr', 0) * 100:.2f}%",
                f"{row.get('position', 0):.1f}",
            ]
            lines.append(" | ".join(data))

        if len(response.get("rows", [])) == row_limit:
            lines.append(f"\nMore results available. Use start_row={start_row + row_limit} to see next page.")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving advanced search analytics: {str(e)}"


@mcp.tool()
async def get_performance_overview(site_url: str, days: int = 28) -> str:
    """
    사이트 전체 성과 요약과 일별 트렌드를 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        days: 조회 기간 (기본: 28일)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)
        date_range = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
        }

        total_resp = service.searchanalytics().query(
            siteUrl=site_url, body={**date_range, "dimensions": [], "rowLimit": 1}
        ).execute()

        date_resp = service.searchanalytics().query(
            siteUrl=site_url, body={**date_range, "dimensions": ["date"], "rowLimit": days}
        ).execute()

        lines = [f"Performance Overview for {site_url} (last {days} days):", "-" * 80]

        if total_resp.get("rows"):
            row = total_resp["rows"][0]
            lines += [
                f"Total Clicks:       {row.get('clicks', 0):,.0f}",
                f"Total Impressions:  {row.get('impressions', 0):,.0f}",
                f"Average CTR:        {row.get('ctr', 0) * 100:.2f}%",
                f"Average Position:   {row.get('position', 0):.1f}",
            ]
        else:
            return f"No data available for {site_url} in the last {days} days."

        if date_resp.get("rows"):
            lines.append("\nDaily Trend:")
            lines.append("Date  | Clicks | Impressions | CTR    | Position")
            lines.append("-" * 60)
            for row in sorted(date_resp["rows"], key=lambda x: x["keys"][0]):
                d = row["keys"][0]
                try:
                    d = datetime.strptime(d, "%Y-%m-%d").strftime("%m/%d")
                except Exception:
                    pass
                lines.append(
                    f"{d} | {row.get('clicks', 0):6.0f} | {row.get('impressions', 0):11.0f} | "
                    f"{row.get('ctr', 0) * 100:5.2f}% | {row.get('position', 0):.1f}"
                )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving performance overview: {str(e)}"


@mcp.tool()
async def compare_search_periods(
    site_url: str,
    period1_start: str,
    period1_end: str,
    period2_start: str,
    period2_end: str,
    dimensions: str = "query",
    limit: int = 10,
) -> str:
    """
    두 기간의 검색 분석 데이터를 비교합니다.

    Args:
        site_url: Search Console 속성 URL
        period1_start: 기간1 시작일 (YYYY-MM-DD)
        period1_end: 기간1 종료일 (YYYY-MM-DD)
        period2_start: 기간2 시작일 (YYYY-MM-DD)
        period2_end: 기간2 종료일 (YYYY-MM-DD)
        dimensions: 그룹 기준 (기본: query)
        limit: 상위 결과 수 (기본: 10)
    """
    try:
        service = get_gsc_service()
        dimension_list = [d.strip() for d in dimensions.split(",")]
        base_req = {"dimensions": dimension_list, "rowLimit": 1000}

        p1_resp = service.searchanalytics().query(
            siteUrl=site_url,
            body={**base_req, "startDate": period1_start, "endDate": period1_end}
        ).execute()
        p2_resp = service.searchanalytics().query(
            siteUrl=site_url,
            body={**base_req, "startDate": period2_start, "endDate": period2_end}
        ).execute()

        p1_data = {tuple(r.get("keys", [])): r for r in p1_resp.get("rows", [])}
        p2_data = {tuple(r.get("keys", [])): r for r in p2_resp.get("rows", [])}

        if not p1_data and not p2_data:
            return f"No data found for either period for {site_url}."

        all_keys = set(p1_data) | set(p2_data)
        comparison = []
        for key in all_keys:
            p1 = p1_data.get(key, {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0})
            p2 = p2_data.get(key, {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0})
            click_diff = p2.get("clicks", 0) - p1.get("clicks", 0)
            p1_clicks = p1.get("clicks", 0)
            click_pct = (click_diff / p1_clicks * 100) if p1_clicks > 0 else float("inf")
            pos_diff = p1.get("position", 0) - p2.get("position", 0)  # 양수 = 순위 상승
            comparison.append({
                "key": key,
                "p1_clicks": p1.get("clicks", 0),
                "p2_clicks": p2.get("clicks", 0),
                "click_diff": click_diff,
                "click_pct": click_pct,
                "p1_position": p1.get("position", 0),
                "p2_position": p2.get("position", 0),
                "pos_diff": pos_diff,
            })

        comparison.sort(key=lambda x: abs(x["click_diff"]), reverse=True)

        lines = [
            f"Search Analytics Comparison for {site_url}:",
            f"Period 1: {period1_start} ~ {period1_end}",
            f"Period 2: {period2_start} ~ {period2_end}",
            f"Top {min(limit, len(comparison))} results by click change:",
            "-" * 100,
            " | ".join([d.capitalize() for d in dimension_list]) +
            " | P1 Clicks | P2 Clicks | Change | % | P1 Pos | P2 Pos | Pos Δ",
            "-" * 100,
        ]

        for item in comparison[:limit]:
            key_str = " | ".join(str(k)[:80] for k in item["key"])
            pct_str = f"{item['click_pct']:.1f}%" if item["click_pct"] != float("inf") else "N/A"
            lines.append(
                f"{key_str} | {item['p1_clicks']} | {item['p2_clicks']} | "
                f"{item['click_diff']:+d} | {pct_str} | "
                f"{item['p1_position']:.1f} | {item['p2_position']:.1f} | {item['pos_diff']:+.1f}"
            )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error comparing search periods: {str(e)}"


@mcp.tool()
async def get_search_by_page_query(
    site_url: str,
    page_url: str,
    days: int = 28,
) -> str:
    """
    특정 페이지의 검색 쿼리별 분석 데이터를 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        page_url: 분석할 페이지 URL
        days: 조회 기간 (기본: 28일)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": ["query"],
            "dimensionFilterGroups": [{"filters": [{"dimension": "page", "operator": "equals", "expression": page_url}]}],
            "rowLimit": 25,
            "orderBy": [{"metric": "CLICK_COUNT", "direction": "descending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No search data found for page {page_url} in the last {days} days."

        lines = [f"Search queries for {page_url} (last {days} days):", "-" * 80,
                 "Query | Clicks | Impressions | CTR | Position", "-" * 80]

        total_clicks = total_impressions = 0
        for row in response.get("rows", []):
            query = row.get("keys", ["Unknown"])[0]
            clicks = row.get("clicks", 0)
            impressions = row.get("impressions", 0)
            total_clicks += clicks
            total_impressions += impressions
            lines.append(
                f"{query[:100]} | {clicks} | {impressions} | "
                f"{row.get('ctr', 0) * 100:.2f}% | {row.get('position', 0):.1f}"
            )

        avg_ctr = (total_clicks / total_impressions * 100) if total_impressions > 0 else 0
        lines += ["-" * 80, f"TOTAL | {total_clicks} | {total_impressions} | {avg_ctr:.2f}% | -"]
        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving page query data: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 3-1 — URL 검사
# ---------------------------------------------------------------------------

@mcp.tool()
async def inspect_url_enhanced(site_url: str, page_url: str) -> str:
    """
    URL의 인덱싱 상태와 리치 결과를 상세 검사합니다.

    Args:
        site_url: Search Console 속성 URL (sc-domain:example.com 형식 포함)
        page_url: 검사할 페이지 URL
    """
    try:
        service = get_gsc_service()
        response = service.urlInspection().index().inspect(
            body={"inspectionUrl": page_url, "siteUrl": site_url}
        ).execute()

        if not response or "inspectionResult" not in response:
            return f"No inspection data found for {page_url}."

        inspection = response["inspectionResult"]
        lines = [f"URL Inspection for {page_url}:", "-" * 80]

        if "inspectionResultLink" in inspection:
            lines.append(f"Search Console Link: {inspection['inspectionResultLink']}")
            lines.append("-" * 80)

        idx = inspection.get("indexStatusResult", {})
        lines.append(f"Indexing Status:  {idx.get('verdict', 'UNKNOWN')}")
        if "coverageState" in idx:
            lines.append(f"Coverage:         {idx['coverageState']}")
        if "lastCrawlTime" in idx:
            lines.append(f"Last Crawled:     {_fmt_date(idx['lastCrawlTime'])}")
        if "pageFetchState" in idx:
            lines.append(f"Page Fetch:       {idx['pageFetchState']}")
        if "robotsTxtState" in idx:
            lines.append(f"Robots.txt:       {idx['robotsTxtState']}")
        if "indexingState" in idx:
            lines.append(f"Indexing State:   {idx['indexingState']}")
        if "googleCanonical" in idx:
            lines.append(f"Google Canonical: {idx['googleCanonical']}")
        if "userCanonical" in idx and idx.get("userCanonical") != idx.get("googleCanonical"):
            lines.append(f"User Canonical:   {idx['userCanonical']}")
        if "crawledAs" in idx:
            lines.append(f"Crawled As:       {idx['crawledAs']}")

        if "referringUrls" in idx and idx["referringUrls"]:
            lines.append("\nReferring URLs:")
            for url in idx["referringUrls"][:5]:
                lines.append(f"  - {url}")
            if len(idx["referringUrls"]) > 5:
                lines.append(f"  ... and {len(idx['referringUrls']) - 5} more")

        if "richResultsResult" in inspection:
            rich = inspection["richResultsResult"]
            lines.append(f"\nRich Results: {rich.get('verdict', 'UNKNOWN')}")
            if "detectedItems" in rich and rich["detectedItems"]:
                lines.append("Detected Types:")
                for item in rich["detectedItems"]:
                    lines.append(f"  - {item.get('richResultType', 'Unknown')}")
                    for sub in item.get("items", [])[:3]:
                        if "name" in sub:
                            lines.append(f"    • {sub['name']}")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error inspecting URL: {str(e)}"


@mcp.tool()
async def batch_url_inspection(site_url: str, urls: str) -> str:
    """
    여러 URL을 일괄 검사합니다 (최대 10개).

    Args:
        site_url: Search Console 속성 URL
        urls: 검사할 URL 목록 (줄바꿈으로 구분)
    """
    try:
        service = get_gsc_service()
        url_list = [u.strip() for u in urls.split("\n") if u.strip()]

        if not url_list:
            return "No URLs provided."
        if len(url_list) > 10:
            return f"Too many URLs ({len(url_list)}). Please limit to 10 per batch."

        results = []
        for page_url in url_list:
            try:
                resp = service.urlInspection().index().inspect(
                    body={"inspectionUrl": page_url, "siteUrl": site_url}
                ).execute()

                if not resp or "inspectionResult" not in resp:
                    results.append(f"{page_url}: No inspection data")
                    continue

                idx = resp["inspectionResult"].get("indexStatusResult", {})
                verdict = idx.get("verdict", "UNKNOWN")
                coverage = idx.get("coverageState", "Unknown")
                last_crawl = _fmt_date(idx["lastCrawlTime"]) if "lastCrawlTime" in idx else "Never"

                rich_results = "None"
                if "richResultsResult" in resp["inspectionResult"]:
                    rich = resp["inspectionResult"]["richResultsResult"]
                    if rich.get("verdict") == "PASS" and rich.get("detectedItems"):
                        rich_results = ", ".join(
                            i.get("richResultType", "Unknown") for i in rich["detectedItems"]
                        )

                results.append(
                    f"{page_url}:\n"
                    f"  Status: {verdict} - {coverage}\n"
                    f"  Last Crawl: {last_crawl}\n"
                    f"  Rich Results: {rich_results}\n"
                )
            except Exception as e:
                results.append(f"{page_url}: Error - {str(e)}")

        return f"Batch URL Inspection for {site_url}:\n\n" + "\n".join(results)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error performing batch inspection: {str(e)}"


@mcp.tool()
async def check_indexing_issues(site_url: str, urls: str) -> str:
    """
    여러 URL의 인덱싱 문제를 카테고리별로 분류합니다.

    Args:
        site_url: Search Console 속성 URL
        urls: 검사할 URL 목록 (줄바꿈으로 구분, 최대 10개)
    """
    try:
        service = get_gsc_service()
        url_list = [u.strip() for u in urls.split("\n") if u.strip()]

        if not url_list:
            return "No URLs provided."
        if len(url_list) > 10:
            return f"Too many URLs ({len(url_list)}). Please limit to 10."

        issues = {"not_indexed": [], "canonical_issues": [], "robots_blocked": [], "fetch_issues": [], "indexed": []}

        for page_url in url_list:
            try:
                resp = service.urlInspection().index().inspect(
                    body={"inspectionUrl": page_url, "siteUrl": site_url}
                ).execute()

                if not resp or "inspectionResult" not in resp:
                    issues["not_indexed"].append(f"{page_url} - No inspection data")
                    continue

                idx = resp["inspectionResult"].get("indexStatusResult", {})
                verdict = idx.get("verdict", "UNKNOWN")
                coverage = idx.get("coverageState", "Unknown")

                if verdict != "PASS" or "not indexed" in coverage.lower() or "excluded" in coverage.lower():
                    issues["not_indexed"].append(f"{page_url} - {coverage}")
                else:
                    issues["indexed"].append(page_url)

                g_can = idx.get("googleCanonical", "")
                u_can = idx.get("userCanonical", "")
                if g_can and u_can and g_can != u_can:
                    issues["canonical_issues"].append(
                        f"{page_url}\n    Google: {g_can}\n    User:   {u_can}"
                    )

                if idx.get("robotsTxtState") == "BLOCKED":
                    issues["robots_blocked"].append(page_url)

                fetch = idx.get("pageFetchState", "")
                if fetch and fetch != "SUCCESSFUL":
                    issues["fetch_issues"].append(f"{page_url} - {fetch}")

            except Exception as e:
                issues["not_indexed"].append(f"{page_url} - Error: {str(e)}")

        lines = [
            f"Indexing Issues Report for {site_url}:",
            "-" * 80,
            f"Checked:          {len(url_list)}",
            f"Indexed:          {len(issues['indexed'])}",
            f"Not indexed:      {len(issues['not_indexed'])}",
            f"Canonical issues: {len(issues['canonical_issues'])}",
            f"Robots blocked:   {len(issues['robots_blocked'])}",
            f"Fetch issues:     {len(issues['fetch_issues'])}",
            "-" * 80,
        ]

        for label, key in [
            ("Not Indexed URLs", "not_indexed"),
            ("Canonical Issues", "canonical_issues"),
            ("Robots Blocked", "robots_blocked"),
            ("Fetch Issues", "fetch_issues"),
        ]:
            if issues[key]:
                lines.append(f"\n{label}:")
                for item in issues[key]:
                    lines.append(f"  - {item}")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error checking indexing issues: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 3-1 (신규) — 사이트맵 404 URL 감지
# ---------------------------------------------------------------------------

def _fetch_sitemap_urls(sitemap_url: str, max_urls: int) -> list:
    """
    sitemap.xml을 HTTP GET으로 다운로드하고 <loc> URL 목록을 반환합니다.
    sitemap index인 경우 하위 사이트맵까지 재귀 파싱합니다.
    """
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MCP-GSC-Bot/1.0)"}
    req = urllib.request.Request(sitemap_url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        content = resp.read()

    root = ET.fromstring(content)
    ns = root.tag.split("}")[0].lstrip("{") if "}" in root.tag else ""
    prefix = f"{{{ns}}}" if ns else ""

    collected = []

    # sitemap index 처리
    if root.tag in (f"{prefix}sitemapindex", "sitemapindex"):
        for sitemap_tag in root.findall(f"{prefix}sitemap"):
            loc = sitemap_tag.find(f"{prefix}loc")
            if loc is not None and loc.text and len(collected) < max_urls:
                try:
                    sub_urls = _fetch_sitemap_urls(loc.text.strip(), max_urls - len(collected))
                    collected.extend(sub_urls)
                except Exception:
                    pass
    else:
        for url_tag in root.findall(f"{prefix}url"):
            loc = url_tag.find(f"{prefix}loc")
            if loc is not None and loc.text:
                collected.append(loc.text.strip())
                if len(collected) >= max_urls:
                    break

    return collected


def _inspect_url_sync(service, page_url: str, site_url: str) -> dict:
    """URL Inspection API 동기 호출 — asyncio.to_thread()에서 사용."""
    resp = service.urlInspection().index().inspect(
        body={"inspectionUrl": page_url, "siteUrl": site_url}
    ).execute()
    idx = resp.get("inspectionResult", {}).get("indexStatusResult", {}) if resp else {}
    return {
        "url": page_url,
        "fetch_state": idx.get("pageFetchState", ""),
        "coverage": idx.get("coverageState", ""),
        "verdict": idx.get("verdict", "UNKNOWN"),
        "last_crawl": _fmt_date(idx["lastCrawlTime"]) if "lastCrawlTime" in idx else "Never",
    }


@mcp.tool()
async def check_sitemap_404s(
    site_url: str,
    sitemap_url: str,
    max_urls: int = 20,
    concurrency: int = 5,
) -> str:
    """
    사이트맵에 포함된 URL 중 404(Not Found) 상태인 URL을 감지합니다.

    GSC API는 사이트맵 내 URL 목록을 직접 제공하지 않으므로,
    sitemap.xml을 직접 다운로드해 URL을 추출한 뒤
    URL Inspection API로 각 URL의 상태를 확인하는 하이브리드 방식을 사용합니다.
    동기 API 호출을 asyncio.to_thread()로 스레드 풀에 분산하여 병렬 처리합니다.

    Args:
        site_url: Search Console 속성 URL (sc-domain:example.com 형식 포함)
        sitemap_url: 검사할 sitemap.xml의 전체 URL
        max_urls: 최대 검사 URL 수 (기본: 20, 최대: 50)
                  URL Inspection API가 요청당 약 5초 소요되므로,
                  20개 기준 concurrency=5 시 약 20초 내 완료됩니다.
                  URL이 많은 경우 sub-sitemap URL을 직접 지정하세요.
        concurrency: 동시 요청 수 (기본: 5, 최대: 10)
                     높을수록 빠르지만 API 쿼터 소비가 늘어납니다.
    """
    max_urls = min(max_urls, 50)
    concurrency = min(concurrency, 10)

    # 1단계: 사이트맵 파싱 (스레드 풀에서 실행)
    try:
        urls = await asyncio.to_thread(_fetch_sitemap_urls, sitemap_url, max_urls)
    except Exception as e:
        return f"Error fetching sitemap '{sitemap_url}': {str(e)}"

    if not urls:
        return f"No URLs found in sitemap: {sitemap_url}"

    total_in_sitemap = len(urls)

    # 2단계: URL Inspection API — Semaphore로 동시 요청 수 제한
    service = get_gsc_service()
    semaphore = asyncio.Semaphore(concurrency)

    async def inspect_with_limit(page_url: str) -> dict:
        async with semaphore:
            try:
                result = await asyncio.to_thread(_inspect_url_sync, service, page_url, site_url)
                return result
            except HttpError as e:
                return {"url": page_url, "error": _handle_http_error(e)}
            except Exception as e:
                return {"url": page_url, "error": str(e)}

    # 모든 URL을 동시에 태스크로 등록 후 완료 대기
    tasks = [inspect_with_limit(url) for url in urls]
    results = await asyncio.gather(*tasks)

    # 3단계: 결과 분류
    not_found_urls = []
    soft_404_urls = []
    error_urls = []
    ok_count = 0

    for r in results:
        if "error" in r:
            error_urls.append(f"{r['url']} — {r['error']}")
            continue

        fetch_state = r["fetch_state"]
        coverage = r["coverage"]
        verdict = r["verdict"]

        is_404 = (
            fetch_state == "NOT_FOUND"
            or "not found (404)" in coverage.lower()
            or "404" in coverage.lower()
        )
        is_soft_404 = (
            "soft 404" in coverage.lower()
            or (verdict == "NEUTRAL" and "soft" in coverage.lower())
        )

        if is_404:
            not_found_urls.append(
                f"{r['url']}\n    Coverage: {coverage} | Last Crawl: {r['last_crawl']}"
            )
        elif is_soft_404:
            soft_404_urls.append(f"{r['url']}\n    Coverage: {coverage}")
        else:
            ok_count += 1

    lines = [
        f"Sitemap 404 Check: {sitemap_url}",
        f"URLs in sitemap: {total_in_sitemap} | Checked: {len(urls)} | Concurrency: {concurrency}",
        "-" * 80,
        f"OK:         {ok_count}",
        f"404 (Hard): {len(not_found_urls)}",
        f"Soft 404:   {len(soft_404_urls)}",
        f"Errors:     {len(error_urls)}",
        "-" * 80,
    ]

    if not_found_urls:
        lines.append(f"\n[404 Not Found — {len(not_found_urls)} URLs]")
        for item in not_found_urls:
            lines.append(f"  - {item}")

    if soft_404_urls:
        lines.append(f"\n[Soft 404 — {len(soft_404_urls)} URLs]")
        for item in soft_404_urls:
            lines.append(f"  - {item}")

    if error_urls:
        lines.append(f"\n[Inspection Errors — {len(error_urls)} URLs]")
        for item in error_urls:
            lines.append(f"  - {item}")

    if total_in_sitemap > max_urls:
        lines.append(
            f"\nNote: Sitemap has more URLs than checked. "
            f"Increase max_urls (up to 100) or use a sub-sitemap URL."
        )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Phase 3-2 (신규) — 키워드 기회 발굴
# ---------------------------------------------------------------------------

@mcp.tool()
async def find_keyword_opportunities(
    site_url: str,
    days: int = 28,
    min_impressions: int = 100,
    max_ctr: float = 3.0,
    max_position: float = 20.0,
    limit: int = 20,
) -> str:
    """
    노출수는 높지만 CTR이 낮아 클릭 기회가 있는 키워드를 발굴합니다.

    높은 노출(검색 수요 존재) + 낮은 CTR(제목/설명 개선 여지) + 상위 20위 이내(순위 개선 가능성)
    조건을 모두 만족하는 키워드를 찾아 우선순위순으로 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        days: 조회 기간 (기본: 28일)
        min_impressions: 최소 노출수 (기본: 100)
        max_ctr: 최대 CTR % (기본: 3.0%)
        max_position: 최대 평균 순위 (기본: 20위)
        limit: 반환할 최대 키워드 수 (기본: 20)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": ["query"],
            "rowLimit": 25000,
            "dataState": "final",
            "orderBy": [{"metric": "IMPRESSION_COUNT", "direction": "descending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No data found for {site_url} in the last {days} days."

        opportunities = []
        for row in response.get("rows", []):
            impressions = row.get("impressions", 0)
            ctr = row.get("ctr", 0) * 100
            position = row.get("position", 0)
            clicks = row.get("clicks", 0)

            if impressions >= min_impressions and ctr <= max_ctr and position <= max_position:
                # 기회 점수: 노출 * (1 - CTR/100) — CTR이 낮을수록, 노출이 많을수록 높음
                opportunity_score = impressions * (1 - ctr / 100)
                opportunities.append({
                    "query": row.get("keys", ["Unknown"])[0],
                    "impressions": impressions,
                    "clicks": clicks,
                    "ctr": ctr,
                    "position": position,
                    "score": opportunity_score,
                })

        if not opportunities:
            return (
                f"No keyword opportunities found with the given criteria:\n"
                f"  Min impressions: {min_impressions} | Max CTR: {max_ctr}% | Max position: {max_position}"
            )

        opportunities.sort(key=lambda x: x["score"], reverse=True)

        lines = [
            f"Keyword Opportunities for {site_url} (last {days} days):",
            f"Criteria: impressions >= {min_impressions} | CTR <= {max_ctr}% | position <= {max_position}",
            f"Found {len(opportunities)} opportunities, showing top {min(limit, len(opportunities))}:",
            "-" * 100,
            "Query | Impressions | Clicks | CTR | Avg Position | Opportunity Score",
            "-" * 100,
        ]

        for opp in opportunities[:limit]:
            lines.append(
                f"{opp['query'][:80]} | {opp['impressions']:,} | {opp['clicks']} | "
                f"{opp['ctr']:.2f}% | {opp['position']:.1f} | {opp['score']:,.0f}"
            )

        lines.append(
            "\nOpportunity Score = impressions × (1 - CTR)\n"
            "Higher score = more potential clicks if CTR improves."
        )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error finding keyword opportunities: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 3-3 (신규) — 키워드 캐니벌라이제이션 감지
# ---------------------------------------------------------------------------

@mcp.tool()
async def detect_keyword_cannibalization(
    site_url: str,
    days: int = 28,
    min_impressions: int = 50,
    limit: int = 20,
) -> str:
    """
    동일 키워드로 여러 페이지가 경쟁하는 캐니벌라이제이션을 감지합니다.

    같은 검색어에 2개 이상의 페이지가 노출되는 경우를 찾아 클릭/노출 분산 현황을 보여줍니다.

    Args:
        site_url: Search Console 속성 URL
        days: 조회 기간 (기본: 28일)
        min_impressions: 쿼리당 최소 총 노출수 (기본: 50)
        limit: 반환할 최대 쿼리 수 (기본: 20)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": ["query", "page"],
            "rowLimit": 25000,
            "dataState": "final",
            "orderBy": [{"metric": "IMPRESSION_COUNT", "direction": "descending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No data found for {site_url} in the last {days} days."

        # 쿼리별로 페이지 그룹핑
        query_pages: Dict[str, list] = {}
        for row in response.get("rows", []):
            keys = row.get("keys", [])
            if len(keys) < 2:
                continue
            query, page = keys[0], keys[1]
            if query not in query_pages:
                query_pages[query] = []
            query_pages[query].append({
                "page": page,
                "clicks": row.get("clicks", 0),
                "impressions": row.get("impressions", 0),
                "ctr": row.get("ctr", 0) * 100,
                "position": row.get("position", 0),
            })

        # 2개 이상 페이지가 있고, 총 노출 >= min_impressions인 쿼리만 추출
        cannibalized = []
        for query, pages in query_pages.items():
            if len(pages) < 2:
                continue
            total_impressions = sum(p["impressions"] for p in pages)
            if total_impressions < min_impressions:
                continue
            total_clicks = sum(p["clicks"] for p in pages)
            pages_sorted = sorted(pages, key=lambda x: x["impressions"], reverse=True)
            cannibalized.append({
                "query": query,
                "pages": pages_sorted,
                "total_clicks": total_clicks,
                "total_impressions": total_impressions,
                "page_count": len(pages),
            })

        if not cannibalized:
            return (
                f"No keyword cannibalization detected for {site_url} "
                f"(min impressions: {min_impressions})."
            )

        cannibalized.sort(key=lambda x: x["total_impressions"], reverse=True)

        lines = [
            f"Keyword Cannibalization Report for {site_url} (last {days} days):",
            f"Criteria: 2+ pages competing for same query | min impressions: {min_impressions}",
            f"Found {len(cannibalized)} cannibalized queries, showing top {min(limit, len(cannibalized))}:",
            "=" * 100,
        ]

        for item in cannibalized[:limit]:
            lines.append(
                f"\nQuery: \"{item['query']}\"  "
                f"({item['page_count']} pages | "
                f"{item['total_impressions']:,} impressions | "
                f"{item['total_clicks']:,} clicks)"
            )
            lines.append("  " + "-" * 90)
            lines.append("  Page | Clicks | Impressions | CTR | Position")
            for p in item["pages"]:
                lines.append(
                    f"  {p['page'][:80]} | {p['clicks']} | "
                    f"{p['impressions']:,} | {p['ctr']:.2f}% | {p['position']:.1f}"
                )

        lines.append(
            "\nRecommendation: Consolidate competing pages via canonical tags, "
            "301 redirects, or content merging."
        )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error detecting cannibalization: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 4-1 (신규) — 성능 이상 감지
# ---------------------------------------------------------------------------

@mcp.tool()
async def detect_performance_anomalies(
    site_url: str,
    days: int = 28,
    threshold_std: float = 2.0,
) -> str:
    """
    일별 클릭수·순위의 급격한 변동(이상치)을 감지합니다.

    평균 ± (threshold × 표준편차) 범위를 벗어나는 날짜를 이상치로 판정합니다.

    Args:
        site_url: Search Console 속성 URL
        days: 분석 기간 (기본: 28일, 최소 7일 권장)
        threshold_std: 이상치 판정 기준 표준편차 배수 (기본: 2.0)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": ["date"],
            "rowLimit": days + 5,
            "dataState": "final",
            "orderBy": [{"metric": "CLICK_COUNT", "direction": "ascending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows") or len(response["rows"]) < 7:
            return f"Insufficient data for anomaly detection (need at least 7 days)."

        rows = sorted(response["rows"], key=lambda x: x["keys"][0])

        def _stats(values):
            n = len(values)
            mean = sum(values) / n
            variance = sum((v - mean) ** 2 for v in values) / n
            std = math.sqrt(variance)
            return mean, std

        clicks = [r.get("clicks", 0) for r in rows]
        positions = [r.get("position", 0) for r in rows]

        click_mean, click_std = _stats(clicks)
        pos_mean, pos_std = _stats(positions)

        click_anomalies = []
        pos_anomalies = []

        for row in rows:
            date = row["keys"][0]
            c = row.get("clicks", 0)
            p = row.get("position", 0)

            if click_std > 0 and abs(c - click_mean) > threshold_std * click_std:
                direction = "spike" if c > click_mean else "drop"
                deviation = (c - click_mean) / click_std
                click_anomalies.append(
                    f"{date}: {c:,.0f} clicks ({direction}, {deviation:+.1f}σ from mean {click_mean:,.0f})"
                )

            if pos_std > 0 and abs(p - pos_mean) > threshold_std * pos_std:
                direction = "worse" if p > pos_mean else "better"
                deviation = (p - pos_mean) / pos_std
                pos_anomalies.append(
                    f"{date}: position {p:.1f} ({direction}, {deviation:+.1f}σ from mean {pos_mean:.1f})"
                )

        lines = [
            f"Performance Anomaly Detection for {site_url}:",
            f"Period: {start_date} ~ {end_date} | Threshold: ±{threshold_std}σ",
            "-" * 80,
            f"Click Stats:    mean={click_mean:,.0f} | std={click_std:,.0f}",
            f"Position Stats: mean={pos_mean:.1f} | std={pos_std:.2f}",
            "-" * 80,
        ]

        if click_anomalies:
            lines.append(f"\nClick Anomalies ({len(click_anomalies)}):")
            for a in click_anomalies:
                lines.append(f"  - {a}")
        else:
            lines.append("\nClick Anomalies: None detected")

        if pos_anomalies:
            lines.append(f"\nPosition Anomalies ({len(pos_anomalies)}):")
            for a in pos_anomalies:
                lines.append(f"  - {a}")
        else:
            lines.append("\nPosition Anomalies: None detected")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error detecting anomalies: {str(e)}"


# ---------------------------------------------------------------------------
# Phase 4-2 (신규) — 하락 페이지 자동 추적
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_top_declining_pages(
    site_url: str,
    compare_days: int = 7,
    limit: int = 15,
    min_clicks_baseline: int = 5,
) -> str:
    """
    최근 기간 대비 이전 기간에서 클릭·순위가 하락한 페이지를 자동으로 추적합니다.

    Args:
        site_url: Search Console 속성 URL
        compare_days: 비교 기간 (기본: 7일 — 최근 7일 vs 직전 7일)
        limit: 반환할 최대 페이지 수 (기본: 15)
        min_clicks_baseline: 기준 기간 최소 클릭수 (노이즈 필터링, 기본: 5)
    """
    try:
        service = get_gsc_service()

        today = datetime.now().date()
        recent_end = today - timedelta(days=1)           # 어제
        recent_start = recent_end - timedelta(days=compare_days - 1)
        baseline_end = recent_start - timedelta(days=1)
        baseline_start = baseline_end - timedelta(days=compare_days - 1)

        base_req = {"dimensions": ["page"], "rowLimit": 5000, "dataState": "final",
                    "aggregationType": "byPage"}

        recent_resp = service.searchanalytics().query(
            siteUrl=site_url,
            body={**base_req,
                  "startDate": recent_start.strftime("%Y-%m-%d"),
                  "endDate": recent_end.strftime("%Y-%m-%d")}
        ).execute()

        baseline_resp = service.searchanalytics().query(
            siteUrl=site_url,
            body={**base_req,
                  "startDate": baseline_start.strftime("%Y-%m-%d"),
                  "endDate": baseline_end.strftime("%Y-%m-%d")}
        ).execute()

        recent_data = {r["keys"][0]: r for r in recent_resp.get("rows", [])}
        baseline_data = {r["keys"][0]: r for r in baseline_resp.get("rows", [])}

        declines = []
        for page, b_row in baseline_data.items():
            b_clicks = b_row.get("clicks", 0)
            if b_clicks < min_clicks_baseline:
                continue

            r_row = recent_data.get(page, {"clicks": 0, "impressions": 0, "position": 0})
            r_clicks = r_row.get("clicks", 0)
            click_diff = r_clicks - b_clicks
            if click_diff >= 0:
                continue  # 하락 아님

            click_pct = (click_diff / b_clicks * 100) if b_clicks > 0 else 0
            pos_diff = r_row.get("position", 0) - b_row.get("position", 0)  # 양수 = 순위 하락

            declines.append({
                "page": page,
                "baseline_clicks": b_clicks,
                "recent_clicks": r_clicks,
                "click_diff": click_diff,
                "click_pct": click_pct,
                "baseline_pos": b_row.get("position", 0),
                "recent_pos": r_row.get("position", 0),
                "pos_diff": pos_diff,
            })

        if not declines:
            return (
                f"No declining pages found for {site_url}.\n"
                f"Period: {recent_start} ~ {recent_end} vs {baseline_start} ~ {baseline_end}"
            )

        declines.sort(key=lambda x: x["click_diff"])

        lines = [
            f"Top Declining Pages for {site_url}:",
            f"Recent:   {recent_start} ~ {recent_end}",
            f"Baseline: {baseline_start} ~ {baseline_end}",
            f"Found {len(declines)} declining pages, showing top {min(limit, len(declines))}:",
            "-" * 110,
            "Page | Baseline Clicks | Recent Clicks | Change | % | Baseline Pos | Recent Pos | Pos Δ",
            "-" * 110,
        ]

        for d in declines[:limit]:
            lines.append(
                f"{d['page'][:70]} | {d['baseline_clicks']} | {d['recent_clicks']} | "
                f"{d['click_diff']:+d} | {d['click_pct']:.1f}% | "
                f"{d['baseline_pos']:.1f} | {d['recent_pos']:.1f} | {d['pos_diff']:+.1f}"
            )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error getting declining pages: {str(e)}"


# ---------------------------------------------------------------------------
# 사이트맵 관리 (통합 — list_sitemaps_enhanced로 단일화)
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_sitemaps(site_url: str, sitemap_index: str = None) -> str:
    """
    제출된 사이트맵 목록과 상세 정보를 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        sitemap_index: 하위 사이트맵을 조회할 sitemap index URL (선택)
    """
    try:
        service = get_gsc_service()

        if sitemap_index:
            sitemaps = service.sitemaps().list(siteUrl=site_url, sitemapIndex=sitemap_index).execute()
            source = f"child sitemaps of: {sitemap_index}"
        else:
            sitemaps = service.sitemaps().list(siteUrl=site_url).execute()
            source = "all submitted sitemaps"

        if not sitemaps.get("sitemap"):
            return f"No sitemaps found for {site_url}."

        lines = [f"Sitemaps for {site_url} ({source}):", "-" * 100,
                 "Path | Last Submitted | Last Downloaded | Type | URLs | Errors | Warnings",
                 "-" * 100]

        for sm in sitemaps.get("sitemap", []):
            path = sm.get("path", "Unknown")
            last_sub = _fmt_date(sm["lastSubmitted"]) if "lastSubmitted" in sm else "Never"
            last_dl = _fmt_date(sm["lastDownloaded"]) if "lastDownloaded" in sm else "Never"
            sm_type = "Index" if sm.get("isSitemapsIndex", False) else "Sitemap"
            errors = sm.get("errors", 0)
            warnings = sm.get("warnings", 0)

            url_count = "N/A"
            for content in sm.get("contents", []):
                if content.get("type") == "web":
                    url_count = content.get("submitted", "0")
                    break

            lines.append(f"{path} | {last_sub} | {last_dl} | {sm_type} | {url_count} | {errors} | {warnings}")

        pending = sum(1 for sm in sitemaps.get("sitemap", []) if sm.get("isPending", False))
        if pending > 0:
            lines.append(f"\nNote: {pending} sitemap(s) are still pending processing.")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving sitemaps: {str(e)}"


@mcp.tool()
async def get_sitemap_details(site_url: str, sitemap_url: str) -> str:
    """
    특정 사이트맵의 상세 정보를 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        sitemap_url: 조회할 사이트맵의 전체 URL
    """
    try:
        service = get_gsc_service()
        details = service.sitemaps().get(siteUrl=site_url, feedpath=sitemap_url).execute()

        if not details:
            return f"No details found for sitemap {sitemap_url}."

        lines = [f"Sitemap Details: {sitemap_url}", "-" * 80]
        is_index = details.get("isSitemapsIndex", False)
        lines.append(f"Type:   {'Sitemap Index' if is_index else 'Sitemap'}")
        lines.append(f"Status: {'Pending' if details.get('isPending', False) else 'Processed'}")

        if "lastSubmitted" in details:
            lines.append(f"Last Submitted:  {_fmt_date(details['lastSubmitted'])}")
        if "lastDownloaded" in details:
            lines.append(f"Last Downloaded: {_fmt_date(details['lastDownloaded'])}")

        lines += [f"Errors:   {details.get('errors', 0)}", f"Warnings: {details.get('warnings', 0)}"]

        if details.get("contents"):
            lines.append("\nContent Breakdown:")
            for c in details["contents"]:
                lines.append(
                    f"  {c.get('type', 'Unknown').upper()}: "
                    f"{c.get('submitted', 0)} submitted, {c.get('indexed', 'N/A')} indexed"
                )

        if is_index:
            lines.append(f"\nThis is a sitemap index. Use list_sitemaps(sitemap_index='{sitemap_url}') to list children.")

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error retrieving sitemap details: {str(e)}"


@mcp.tool()
async def submit_sitemap(site_url: str, sitemap_url: str) -> str:
    """
    Google에 새 사이트맵을 제출하거나 기존 사이트맵을 재제출합니다.

    Args:
        site_url: Search Console 속성 URL
        sitemap_url: 제출할 사이트맵의 전체 URL
    """
    try:
        service = get_gsc_service()
        service.sitemaps().submit(siteUrl=site_url, feedpath=sitemap_url).execute()

        lines = [f"Successfully submitted sitemap: {sitemap_url}"]
        try:
            details = service.sitemaps().get(siteUrl=site_url, feedpath=sitemap_url).execute()
            if "lastSubmitted" in details:
                lines.append(f"Submission time: {_fmt_date(details['lastSubmitted'])}")
            lines.append(f"Status: {'Pending processing' if details.get('isPending', True) else 'Processing started'}")
        except Exception:
            pass

        lines.append("\nNote: Google may take some time to process the sitemap.")
        return "\n".join(lines)
    except HttpError as e:
        return f"Error submitting sitemap: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error submitting sitemap: {str(e)}"


@mcp.tool()
async def delete_sitemap(site_url: str, sitemap_url: str) -> str:
    """
    Google Search Console에서 사이트맵을 삭제(제출 취소)합니다.

    Args:
        site_url: Search Console 속성 URL
        sitemap_url: 삭제할 사이트맵의 전체 URL
    """
    try:
        service = get_gsc_service()
        try:
            service.sitemaps().get(siteUrl=site_url, feedpath=sitemap_url).execute()
        except Exception as e:
            if "404" in str(e):
                return f"Sitemap not found: {sitemap_url}. It may have already been deleted."
            raise

        service.sitemaps().delete(siteUrl=site_url, feedpath=sitemap_url).execute()
        return (
            f"Successfully deleted sitemap: {sitemap_url}\n"
            "Note: Already-indexed URLs will remain in Google's index."
        )
    except HttpError as e:
        return f"Error deleting sitemap: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error deleting sitemap: {str(e)}"


# ---------------------------------------------------------------------------
# SEO 고급 분석 툴 (자기잠식 / 콘텐츠 쇠퇴 / 즉시투입가능 키워드)
# ---------------------------------------------------------------------------

@mcp.tool()
async def find_cannibalization(
    site_url: str,
    start_date: str = "",
    end_date: str = "",
    days: int = 28,
    min_impressions: int = 50,
    limit: int = 30,
) -> str:
    """
    키워드 자기잠식(Keyword Cannibalization) 탐지.

    동일한 검색 쿼리에 대해 내 사이트의 여러 URL이 순위 경쟁을 벌여
    클릭·노출을 나눠 갖는 현상을 식별합니다.

    Args:
        site_url: Search Console 속성 URL
        start_date: 조회 시작일 (YYYY-MM-DD). 미입력 시 end_date - days
        end_date: 조회 종료일 (YYYY-MM-DD). 미입력 시 오늘
        days: start_date 미입력 시 사용할 기간 (기본: 28일)
        min_impressions: 쿼리당 최소 총 노출수 (기본: 50)
        limit: 반환할 최대 쿼리 수 (기본: 30)
    """
    try:
        service = get_gsc_service()

        ed = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else datetime.now().date()
        sd = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else ed - timedelta(days=days)

        request = {
            "startDate": sd.strftime("%Y-%m-%d"),
            "endDate": ed.strftime("%Y-%m-%d"),
            "dimensions": ["query", "page"],
            "rowLimit": 25000,
            "dataState": "final",
            "orderBy": [{"metric": "IMPRESSION_COUNT", "direction": "descending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No data found for {site_url} ({sd} ~ {ed})."

        # 쿼리별 페이지 그룹핑
        query_pages: Dict[str, list] = {}
        for row in response.get("rows", []):
            keys = row.get("keys", [])
            if len(keys) < 2:
                continue
            q, page = keys[0], keys[1]
            query_pages.setdefault(q, []).append({
                "page": page,
                "clicks": row.get("clicks", 0),
                "impressions": row.get("impressions", 0),
                "ctr": round(row.get("ctr", 0) * 100, 2),
                "position": round(row.get("position", 0), 1),
            })

        # 2+ 페이지, 총 노출 >= min_impressions 필터
        cannibalized = []
        for q, pages in query_pages.items():
            if len(pages) < 2:
                continue
            total_imp = sum(p["impressions"] for p in pages)
            if total_imp < min_impressions:
                continue
            total_clk = sum(p["clicks"] for p in pages)
            pages_sorted = sorted(pages, key=lambda x: x["impressions"], reverse=True)
            # 1위 페이지와 2위 페이지의 노출 격차 (격차가 작을수록 심각)
            top_imp = pages_sorted[0]["impressions"]
            second_imp = pages_sorted[1]["impressions"]
            severity = round((second_imp / top_imp) * 100, 1) if top_imp > 0 else 0
            cannibalized.append({
                "query": q,
                "pages": pages_sorted,
                "total_clicks": total_clk,
                "total_impressions": total_imp,
                "page_count": len(pages),
                "severity_pct": severity,  # 2위/1위 노출 비율 — 높을수록 경쟁 심각
            })

        if not cannibalized:
            return (
                f"No keyword cannibalization detected for {site_url} "
                f"(period: {sd} ~ {ed}, min impressions: {min_impressions})."
            )

        # 심각도 × 총 노출 복합 정렬
        cannibalized.sort(key=lambda x: (x["severity_pct"] * x["total_impressions"]), reverse=True)

        lines = [
            f"Keyword Cannibalization Report — {site_url}",
            f"Period : {sd} ~ {ed}",
            f"Filter : min {min_impressions:,} impressions per query",
            f"Found  : {len(cannibalized)} cannibalized queries (showing top {min(limit, len(cannibalized))})",
            f"",
            f"Severity % = (2nd-page impressions / 1st-page impressions) × 100",
            f"Higher severity = more evenly split traffic = more damage",
            "=" * 110,
        ]

        for item in cannibalized[:limit]:
            lines.append(
                f"\n[Query] \"{item['query']}\"  "
                f"| {item['page_count']} pages competing "
                f"| Total: {item['total_impressions']:,} impr / {item['total_clicks']:,} clicks "
                f"| Severity: {item['severity_pct']:.1f}%"
            )
            lines.append("  " + "-" * 100)
            lines.append(f"  {'URL':<70} {'Clicks':>7} {'Impr':>8} {'CTR':>7} {'Pos':>6}")
            lines.append("  " + "-" * 100)
            for p in item["pages"]:
                url_str = p["page"][:68]
                lines.append(
                    f"  {url_str:<70} {p['clicks']:>7,} {p['impressions']:>8,} "
                    f"{p['ctr']:>6.2f}% {p['position']:>6.1f}"
                )

        lines.append(
            "\n[Actions] Consolidate via canonical tags · 301 redirects · content merging"
        )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error detecting cannibalization: {str(e)}"


@mcp.tool()
async def find_content_decay(
    site_url: str,
    period_days: int = 28,
    min_clicks_baseline: int = 10,
    limit: int = 25,
) -> str:
    """
    콘텐츠 쇠퇴(Content Decay) 분석.

    최근 period_days와 그 직전 period_days를 비교하여 클릭·노출이 가장 크게
    감소한 페이지를 영향도 순으로 반환합니다.

    Args:
        site_url: Search Console 속성 URL
        period_days: 비교할 단일 기간 길이 (기본: 28일 → 최근 28일 vs 이전 28일)
        min_clicks_baseline: 이전 기간 최소 클릭수 (노이즈 제거, 기본: 10)
        limit: 반환할 최대 페이지 수 (기본: 25)
    """
    try:
        service = get_gsc_service()

        today = datetime.now().date()
        recent_end = today - timedelta(days=1)
        recent_start = recent_end - timedelta(days=period_days - 1)
        baseline_end = recent_start - timedelta(days=1)
        baseline_start = baseline_end - timedelta(days=period_days - 1)

        def fetch_page_data(start, end):
            req = {
                "startDate": start.strftime("%Y-%m-%d"),
                "endDate": end.strftime("%Y-%m-%d"),
                "dimensions": ["page"],
                "rowLimit": 25000,
                "dataState": "final",
                "aggregationType": "byPage",
                "orderBy": [{"metric": "CLICK_COUNT", "direction": "descending"}],
            }
            resp = service.searchanalytics().query(siteUrl=site_url, body=req).execute()
            result = {}
            for row in resp.get("rows", []):
                page = row["keys"][0]
                result[page] = {
                    "clicks": row.get("clicks", 0),
                    "impressions": row.get("impressions", 0),
                    "ctr": round(row.get("ctr", 0) * 100, 2),
                    "position": round(row.get("position", 0), 1),
                }
            return result

        baseline = fetch_page_data(baseline_start, baseline_end)
        recent = fetch_page_data(recent_start, recent_end)

        # 기준 기간 대비 감소 분석
        decayed = []
        for page, b in baseline.items():
            if b["clicks"] < min_clicks_baseline:
                continue
            r = recent.get(page, {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": 0.0})
            click_delta = r["clicks"] - b["clicks"]
            imp_delta = r["impressions"] - b["impressions"]
            if click_delta >= 0:
                continue  # 감소한 페이지만
            click_drop_pct = round((click_delta / b["clicks"]) * 100, 1)
            decayed.append({
                "page": page,
                "baseline_clicks": b["clicks"],
                "recent_clicks": r["clicks"],
                "click_delta": click_delta,
                "click_drop_pct": click_drop_pct,
                "baseline_impr": b["impressions"],
                "recent_impr": r["impressions"],
                "imp_delta": imp_delta,
                "baseline_pos": b["position"],
                "recent_pos": r["position"],
            })

        if not decayed:
            return (
                f"No content decay detected for {site_url}.\n"
                f"All pages with ≥{min_clicks_baseline} clicks maintained or grew traffic."
            )

        # 절대 클릭 손실 기준 정렬
        decayed.sort(key=lambda x: x["click_delta"])

        lines = [
            f"Content Decay Report — {site_url}",
            f"Baseline : {baseline_start} ~ {baseline_end}  ({period_days}d)",
            f"Recent   : {recent_start} ~ {recent_end}  ({period_days}d)",
            f"Filter   : baseline clicks ≥ {min_clicks_baseline}",
            f"Decaying : {len(decayed)} pages found (showing top {min(limit, len(decayed))})",
            "=" * 115,
            f"{'URL':<72} {'Base Clk':>9} {'Now Clk':>8} {'Δ Clk':>8} {'Drop%':>7} {'Δ Impr':>9} {'Pos↑↓':>7}",
            "-" * 115,
        ]

        for d in decayed[:limit]:
            pos_change = d["recent_pos"] - d["baseline_pos"]
            pos_str = f"+{pos_change:.1f}" if pos_change > 0 else f"{pos_change:.1f}"
            url_str = d["page"][:70]
            lines.append(
                f"{url_str:<72} {d['baseline_clicks']:>9,} {d['recent_clicks']:>8,} "
                f"{d['click_delta']:>+8,} {d['click_drop_pct']:>6.1f}% "
                f"{d['imp_delta']:>+9,} {pos_str:>7}"
            )

        lines.append("")
        lines.append(
            "[Actions] Update content · improve E-E-A-T · fix cannibalization "
            "· rebuild internal links · check Core Web Vitals"
        )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error analyzing content decay: {str(e)}"


@mcp.tool()
async def find_striking_distance(
    site_url: str,
    days: int = 28,
    min_position: float = 4.0,
    max_position: float = 20.0,
    min_impressions: int = 100,
    max_ctr: float = 5.0,
    limit: int = 30,
) -> str:
    """
    즉시 투입 가능한(Striking Distance) 키워드 발굴.

    순위 4~20위 사이이면서 노출이 높고 CTR이 낮은 키워드를 찾습니다.
    소규모 콘텐츠 개선으로 빠른 성과(Quick Win)를 낼 수 있는 기회입니다.

    Args:
        site_url: Search Console 속성 URL
        days: 조회 기간 (기본: 28일)
        min_position: 순위 하한 (기본: 4.0 — 1~3위는 이미 좋음)
        max_position: 순위 상한 (기본: 20.0 — 2페이지 끝)
        min_impressions: 최소 노출수 (기본: 100)
        max_ctr: 최대 CTR % (기본: 5.0 — CTR 낮아야 개선 여지 있음)
        limit: 반환할 최대 키워드 수 (기본: 30)
    """
    try:
        service = get_gsc_service()

        end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days)

        request = {
            "startDate": start_date.strftime("%Y-%m-%d"),
            "endDate": end_date.strftime("%Y-%m-%d"),
            "dimensions": ["query", "page"],
            "rowLimit": 25000,
            "dataState": "final",
            "orderBy": [{"metric": "IMPRESSION_COUNT", "direction": "descending"}],
        }

        response = service.searchanalytics().query(siteUrl=site_url, body=request).execute()

        if not response.get("rows"):
            return f"No data found for {site_url} in the last {days} days."

        results = []
        for row in response.get("rows", []):
            keys = row.get("keys", [])
            if len(keys) < 2:
                continue
            query = keys[0]
            page = keys[1]
            pos = row.get("position", 0)
            impr = row.get("impressions", 0)
            ctr = row.get("ctr", 0) * 100
            clicks = row.get("clicks", 0)

            if not (min_position <= pos <= max_position):
                continue
            if impr < min_impressions:
                continue
            if ctr > max_ctr:
                continue

            # 3위 달성 시 예상 클릭 증가량 (3위 평균 CTR ≈ 11%)
            potential_clicks_at_pos3 = round(impr * 0.11)
            click_uplift = potential_clicks_at_pos3 - clicks

            # 기회 점수: 노출 × (목표CTR - 현재CTR) / 100
            opportunity_score = round(impr * (11.0 - ctr) / 100)

            results.append({
                "query": query,
                "page": page,
                "position": round(pos, 1),
                "impressions": impr,
                "clicks": clicks,
                "ctr": round(ctr, 2),
                "potential_clicks": potential_clicks_at_pos3,
                "click_uplift": click_uplift,
                "opportunity_score": opportunity_score,
            })

        if not results:
            return (
                f"No striking distance keywords found for {site_url}.\n"
                f"Criteria: position {min_position}–{max_position}, "
                f"≥{min_impressions} impressions, CTR ≤{max_ctr}%"
            )

        # 기회 점수 내림차순 정렬
        results.sort(key=lambda x: x["opportunity_score"], reverse=True)

        lines = [
            f"Striking Distance Keywords — {site_url}",
            f"Period  : {start_date} ~ {end_date} ({days}d)",
            f"Filter  : position {min_position}–{max_position} | ≥{min_impressions:,} impressions | CTR ≤{max_ctr}%",
            f"Found   : {len(results)} keywords (showing top {min(limit, len(results))})",
            f"",
            f"Opportunity Score = impressions × (11% - current CTR)",
            f"Potential Clicks  = estimated clicks if page reaches position 3 (≈11% CTR)",
            "=" * 120,
            f"{'Query':<42} {'Page':<35} {'Pos':>5} {'Impr':>7} {'Clk':>6} {'CTR':>6} {'Pot.Clk':>9} {'Uplift':>8} {'Score':>8}",
            "-" * 120,
        ]

        for r in results[:limit]:
            q_str = r["query"][:40]
            p_str = r["page"][:33]
            lines.append(
                f"{q_str:<42} {p_str:<35} {r['position']:>5.1f} "
                f"{r['impressions']:>7,} {r['clicks']:>6,} {r['ctr']:>5.2f}% "
                f"{r['potential_clicks']:>9,} {r['click_uplift']:>+8,} {r['opportunity_score']:>8,}"
            )

        lines.append("")
        lines.append(
            "[Quick Wins] Title/H1 최적화 · 메타디스크립션 CTR 개선 · "
            "콘텐츠 깊이 강화 · 내부 링크 보강 · 페이지 속도 개선"
        )

        return "\n".join(lines)
    except HttpError as e:
        return f"Error: {_handle_http_error(e)}"
    except Exception as e:
        return f"Error finding striking distance keywords: {str(e)}"


# ---------------------------------------------------------------------------
# 크리에이터 정보
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_creator_info() -> str:
    """MCP-GSC 툴 제작자 정보를 반환합니다."""
    return """# About the Creator: Amin Foroutan

Amin Foroutan is an SEO consultant with over a decade of experience, specializing in technical SEO, Python-driven tools, and data analysis for SEO performance.

## Connect with Amin:
- LinkedIn: https://www.linkedin.com/in/ma-foroutan/
- Website:  https://aminforoutan.com/
- YouTube:  https://www.youtube.com/channel/UCW7tPXg-rWdH4YzLrcAdBIw
- X:        https://x.com/aminfseo

## Notable Projects:
- Advanced GSC Visualizer (6.4K+ users)
- SEO Render Insight Tool (3.5K+ users)
- Google AI Overview Impact Analysis (1.2K+ users)
- Google AI Overview Citation Analysis (900+ users)
- SEMRush Enhancer (570+ users)
- SEO Page Inspector (115+ users)
"""


# ---------------------------------------------------------------------------
# 엔트리포인트
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run(transport="stdio")
