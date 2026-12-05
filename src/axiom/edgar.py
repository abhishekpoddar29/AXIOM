"""Read comparable full-year facts from SEC EDGAR company-concept records."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from urllib.parse import urlsplit

import aiohttp
from fastmcp.exceptions import ToolError

from axiom.web_http import HTTP_TIMEOUT, request_json, text_prefix

_COMPANY_CONCEPT = "https://data.sec.gov/api/xbrl/companyconcept"
_ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}


def _date(value) -> date | None:
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        except ValueError:
            pass
    return None


def _fact(rows: list, end_date: date, cik: str) -> dict:
    candidates = []
    for item in rows:
        if not isinstance(item, dict) or item.get("form") not in _ANNUAL_FORMS:
            continue
        start, end, filed = (_date(item.get(key)) for key in ("start", "end", "filed"))
        accession, value = item.get("accn"), item.get("val")
        if (
            end != end_date
            or not start
            or not filed
            or filed < end_date
            or not 350 <= (end - start).days + 1 <= 380
            or not isinstance(accession, str)
            or not (
                len(accession) == 20
                and accession[10] == "-"
                and accession[13] == "-"
                and accession.replace("-", "").isascii()
                and accession.replace("-", "").isdigit()
            )
            or type(value) not in {int, float}
        ):
            continue
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            continue
        if amount.is_finite() and abs(amount.adjusted()) <= 100 and len(str(amount)) <= 50:
            candidates.append((filed, accession, start, amount, item["form"]))
    if not candidates:
        raise ToolError(
            f"EDGAR has no matching full-year fact for {end_date}. Check the tag and currency."
        )
    newest = max(row[0] for row in candidates)
    same_date = [row for row in candidates if row[0] == newest]
    if len({(row[2], row[3]) for row in same_date}) != 1:
        raise ToolError(
            f"EDGAR reports conflicting facts for {end_date}. Inspect the original filings."
        )
    filed, accession, start, value, form = max(same_date)
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    return {
        "start": start.isoformat(),
        "end": end_date.isoformat(),
        "filed": filed.isoformat(),
        "form": form,
        "value": str(value),
        "filing_url": f"{folder}/{accession}-index.htm",
    }


async def compare_annual_facts(
    *,
    cik: str,
    taxonomy: str,
    tag: str,
    currency: str,
    earlier_end: str,
    later_end: str,
    user_agent: str,
) -> dict:
    earlier, later = _date(earlier_end), _date(later_end)
    if not earlier or not later or not 350 <= (later - earlier).days <= 380:
        raise ToolError("Supply two consecutive full-year fiscal period end dates in YYYY-MM-DD.")
    if not edgar_user_agent(user_agent):
        raise ToolError("Set AXIOM_SEC_USER_AGENT to your app name and a contact email for EDGAR.")
    currency = currency.upper()
    cik = cik.zfill(10)
    url = f"{_COMPANY_CONCEPT}/CIK{cik}/{taxonomy}/{tag}.json"
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        payload = await request_json(
            session,
            "SEC EDGAR",
            "GET",
            url,
            headers={"User-Agent": user_agent},
            max_bytes=2 * 1_024 * 1_024,
        )
    issuer = payload.get("entityName")
    if (
        str(payload.get("cik")).zfill(10) != cik
        or not isinstance(issuer, str)
        or not issuer.strip()
    ):
        raise ToolError("The EDGAR response did not match the requested issuer CIK.")
    if payload.get("taxonomy") != taxonomy or payload.get("tag") != tag:
        raise ToolError("The EDGAR response did not match the requested financial concept.")
    units = payload.get("units")
    items = units.get(currency) if isinstance(units, dict) else None
    if not isinstance(items, list):
        raise ToolError("EDGAR did not return the requested currency for this financial concept.")
    first, last = _fact(items, earlier, cik), _fact(items, later, cik)
    first_start, last_start = date.fromisoformat(first["start"]), date.fromisoformat(last["start"])
    if (last_start - earlier).days != 1 or abs(
        (earlier - first_start).days - (later - last_start).days
    ) > 8:
        raise ToolError("The filing periods are not comparable consecutive full fiscal years.")
    with localcontext() as context:
        context.prec = 60
        initial, final = Decimal(first["value"]), Decimal(last["value"])
        delta = final - initial
        percent = str(round(delta * 100 / initial, 4)) if initial > 0 else None
    return {
        "provider": "sec-edgar",
        "url": url,
        "cik": cik,
        "issuer": text_prefix(issuer, 250),
        "taxonomy": taxonomy,
        "tag": tag,
        "currency": currency,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "facts": [first, last],
        "absolute_change": str(delta),
        "percentage_change": percent,
        "percentage_change_formula": "(later - earlier) / earlier * 100 for a positive earlier value",
    }


def edgar_host(url: str) -> bool:
    return urlsplit(url).hostname in {"www.sec.gov", "sec.gov", "data.sec.gov"}


def edgar_user_agent(value: str) -> bool:
    return 1 <= len(value) <= 256 and value.isascii() and value.isprintable() and "@" in value
