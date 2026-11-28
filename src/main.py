import asyncio
import re
from typing import Any
import httpx
from apify import Actor

SEARCH_API_URL = "https://itunes.apple.com/search"
LOOKUP_API_URL = "https://itunes.apple.com/lookup"


def extract_app_id(raw_value: str) -> str:
    text = raw_value.strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{5,15}", text):
        return text
    match = re.search(r"/id(\d{5,15})", text)
    if match:
        return match.group(1)
    fallback = re.search(r"\bid(\d{5,15})\b", text)
    return fallback.group(1) if fallback else ""


def to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return default
    return default


def transform_app(item: dict[str, Any], country: str, matched_keyword: str) -> dict[str, Any]:
    price = round(to_float(item.get("price"), 0.0), 2)
    formatted_price = str(item.get("formattedPrice") or ("Free" if price == 0.0 else f"{price}")).strip()

    raw_rating = item.get("averageUserRating")
    rating = round(float(raw_rating), 2) if isinstance(raw_rating, (int, float)) else None
    rating_count = to_int(item.get("userRatingCount"), 0)

    raw_curr_rating = item.get("averageUserRatingForCurrentVersion")
    curr_rating = round(float(raw_curr_rating), 2) if isinstance(raw_curr_rating, (int, float)) else None
    curr_rating_count = to_int(item.get("userRatingCountForCurrentVersion"), 0)

    size_bytes = to_int(item.get("fileSizeBytes"), 0)
    size_mb = round(size_bytes / (1024 * 1024), 2) if size_bytes > 0 else None

    raw_genres = item.get("genres")
    genres = [str(g).strip() for g in raw_genres if g] if isinstance(raw_genres, list) else []

    raw_langs = item.get("languageCodesISO2A")
    languages = [str(code).strip() for code in raw_langs if code] if isinstance(raw_langs, list) else []

    raw_screenshots = item.get("screenshotUrls")
    screenshots = [str(s).strip() for s in raw_screenshots if s][:5] if isinstance(raw_screenshots, list) else []

    return {
        "trackId": str(item.get("trackId") or ""),
        "bundleId": str(item.get("bundleId") or ""),
        "name": str(item.get("trackName") or "").strip(),
        "matchedKeyword": matched_keyword,
        "country": country,
        "developer": str(item.get("sellerName") or item.get("artistName") or "").strip(),
        "developerId": str(item.get("artistId") or ""),
        "developerWebsite": str(item.get("sellerUrl") or "").strip(),
        "developerStoreUrl": str(item.get("artistViewUrl") or "").strip(),
        "primaryGenre": str(item.get("primaryGenreName") or "").strip(),
        "genres": genres,
        "price": price,
        "formattedPrice": formatted_price,
        "currency": str(item.get("currency") or "").strip(),
        "isFree": price == 0.0,
        "rating": rating,
        "ratingCount": rating_count,
        "currentVersionRating": curr_rating,
        "currentVersionRatingCount": curr_rating_count,
        "version": str(item.get("version") or "").strip(),
        "releaseDate": str(item.get("releaseDate") or ""),
        "currentVersionReleaseDate": str(item.get("currentVersionReleaseDate") or ""),
        "contentAdvisoryRating": str(item.get("contentAdvisoryRating") or "").strip(),
        "minimumOsVersion": str(item.get("minimumOsVersion") or "").strip(),
        "fileSizeMB": size_mb,
        "languages": languages[:20],
        "iconUrl": str(item.get("artworkUrl512") or item.get("artworkUrl100") or "").strip(),
        "screenshotUrls": screenshots,
        "appStoreUrl": str(item.get("trackViewUrl") or "").strip(),
        "releaseNotes": str(item.get("releaseNotes") or "").strip()[:1500],
        "description": str(item.get("description") or "").strip()[:3000],
    }


async def fetch_keyword_apps(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    keyword: str,
    country: str,
    platform: str,
    limit: int,
) -> tuple[str, list[dict[str, Any]]]:
    params = {
        "term": keyword,
        "country": country,
        "entity": platform,
        "limit": max(1, min(limit, 200)),
        "lang": "en_us",
    }
    async with semaphore:
        try:
            resp = await client.get(SEARCH_API_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
            results = payload.get("results") if isinstance(payload, dict) else []
            if not isinstance(results, list):
                return keyword, []
            Actor.log.info(f"Keyword '{keyword}' returned {len(results)} apps in storefront '{country}'")
            return keyword, results
        except Exception as exc:
            Actor.log.warning(f"Failed to search keyword '{keyword}': {exc}")
            return keyword, []


async def fetch_lookup_apps(
    client: httpx.AsyncClient,
    app_ids: list[str],
    country: str,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    batch_size = 100
    for i in range(0, len(app_ids), batch_size):
        chunk = app_ids[i : i + batch_size]
        try:
            resp = await client.get(
                LOOKUP_API_URL,
                params={"id": ",".join(chunk), "country": country, "lang": "en_us"},
            )
            resp.raise_for_status()
            payload = resp.json()
            results = payload.get("results") if isinstance(payload, dict) else []
            if isinstance(results, list):
                collected.extend(results)
        except Exception as exc:
            Actor.log.warning(f"Failed lookup batch starting at {i}: {exc}")
    Actor.log.info(f"Direct lookup returned {len(collected)} apps")
    return collected


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        raw_keywords = actor_input.get("searchKeywords")
        raw_direct = actor_input.get("appIdsOrUrls")

        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()] if isinstance(raw_keywords, list) else []
        direct_entries = [str(x).strip() for x in raw_direct if str(x).strip()] if isinstance(raw_direct, list) else []

        if not keywords and not direct_entries:
            keywords = ["crm", "ai notes", "fitness tracker"]

        country = str(actor_input.get("country") or "us").strip().lower() or "us"
        platform = str(actor_input.get("platform") or "software").strip()
        if platform not in {"software", "macSoftware"}:
            platform = "software"

        pricing_filter = str(actor_input.get("pricingFilter") or "all").strip().lower()
        if pricing_filter not in {"all", "free", "paid"}:
            pricing_filter = "all"

        min_rating = max(0.0, min(to_float(actor_input.get("minRating"), 0.0), 5.0))
        min_rating_count = max(0, to_int(actor_input.get("minRatingCount"), 0))
        max_items = max(1, min(to_int(actor_input.get("maxItems"), 100), 2000))

        direct_ids: list[str] = []
        seen_direct: set[str] = set()
        for entry in direct_entries:
            app_id = extract_app_id(entry)
            if app_id and app_id not in seen_direct:
                seen_direct.add(app_id)
                direct_ids.append(app_id)

        headers = {
            "User-Agent": "Apple-AppStore-Intelligence-Extractor/1.0",
            "Accept": "application/json",
        }
        semaphore = asyncio.Semaphore(3)
        per_keyword_limit = 200 if (pricing_filter != "all" or min_rating > 0 or min_rating_count > 0) else min(200, max(50, max_items))

        records: list[dict[str, Any]] = []
        seen_track_ids: set[str] = set()

        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, headers=headers) as client:
            if direct_ids:
                direct_items = await fetch_lookup_apps(client, direct_ids, country)
                for item in direct_items:
                    if not isinstance(item, dict):
                        continue
                    rec = transform_app(item, country, "direct")
                    if rec["trackId"] and rec["trackId"] not in seen_track_ids:
                        seen_track_ids.add(rec["trackId"])
                        records.append(rec)

            if keywords:
                tasks = [
                    fetch_keyword_apps(client, semaphore, kw, country, platform, per_keyword_limit)
                    for kw in keywords
                ]
                search_results = await asyncio.gather(*tasks)
                for kw, items in search_results:
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        rec = transform_app(item, country, kw)
                        if rec["trackId"] and rec["trackId"] not in seen_track_ids:
                            seen_track_ids.add(rec["trackId"])
                            records.append(rec)

        filtered: list[dict[str, Any]] = []
        for rec in records:
            if pricing_filter == "free" and not rec["isFree"]:
                continue
            if pricing_filter == "paid" and rec["isFree"]:
                continue
            if min_rating > 0 and (rec["rating"] is None or rec["rating"] < min_rating):
                continue
            if min_rating_count > 0 and rec["ratingCount"] < min_rating_count:
                continue
            filtered.append(rec)

        filtered.sort(key=lambda r: r.get("ratingCount") or 0, reverse=True)
        final_records = filtered[:max_items]

        chunk_size = 200
        for i in range(0, len(final_records), chunk_size):
            await Actor.push_data(final_records[i : i + chunk_size])

        Actor.log.info(
            f"Extraction complete: collected {len(records)} unique apps, matched {len(filtered)} after filters, exported {len(final_records)} records."
        )
