"""Interpret Pickle's reports, preserving partial results and excluding unrelated payment fields."""

import json
import re
from datetime import date

import booking


class InvalidFilter(ValueError):
    """The requested filter cannot be applied to this result."""


def payments(value):
    rows = value.get("transactions") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        return None
    entries, net = [], 0
    for row in rows:
        if not isinstance(row, dict):
            return None
        day, merchant, amount, kind = (row.get(k) for k in ("date", "merchant", "amount", "kind"))
        if (
            not isinstance(day, str)
            or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
            or not isinstance(merchant, str)
            or not merchant.strip()
            or len(merchant) > 160
            or type(amount) is not int
            or not 0 < amount < 10**13
            or kind not in ("payment", "refund")
        ):
            return None
        try:
            date.fromisoformat(day)
        except ValueError:
            return None
        entries.append({"date": day, "merchant": merchant, "amount": amount, "kind": kind})
        net += amount if kind == "payment" else -amount
    return {"transactions": entries, "reported_net_krw": net, "complete": value.get("complete") is True}


def structured(service, action, value):
    if service == "booking":
        choices = booking.parse_options(value)
        if choices is not None:
            return {"options": choices, "result_status": "reported" if choices else "no_results"}
    elif service == "pay" and action == "history":
        payment = payments(value)
        if payment is not None:
            return {**payment, "result_status": "reported" if payment["complete"] else "partial"}
    elif isinstance(value, str) and value.strip():
        return {"output": value}
    return {"result_status": "unstructured"}


def unpack(plan, value):
    results = []
    for i, (name, action) in enumerate(plan, 1):
        row = value.get(str(i)) if isinstance(value, dict) else None
        result = {"index": i, "service": name, "action": action, "status": "unverified"}
        if isinstance(row, dict) and row.get("status") in ("ok", "unavailable", "approval_required", "failed"):
            if row["status"] == "ok":
                parsed = structured(name, action, row.get("data"))
                if parsed.get("result_status") != "unstructured":
                    result.update(parsed, status="reported")
            else:
                result.update(status=row["status"])
                if isinstance(row.get("data"), str):
                    result["reason"] = row["data"][:300]
        results.append(result)
    return results


def select(result, args):
    """Project completed items without changing the recorded response or invoking Pickle."""
    if result.get("state") != "completed":
        return result
    if "index" in args:
        rows = result.get("items", [])
        if args["index"] > len(rows):
            raise InvalidFilter("Choose an existing batch item index.")
        result = {**result, "items": [rows[args["index"] - 1]]}
    if "contains" not in args:
        return result
    needle = args["contains"].strip().casefold()
    if not needle:
        raise InvalidFilter("Expected nonempty filter text.")
    for field in ("transactions", "options", "items"):
        if isinstance(result.get(field), list):
            rows = [row for row in result[field] if needle in json.dumps(row, ensure_ascii=False).casefold()]
            filtered = {**result, field: rows, "filtered": True}
            if field == "transactions":
                filtered["filtered_net_krw"] = sum(
                    t["amount"] if t["kind"] == "payment" else -t["amount"] for t in rows
                )
            return filtered
    raise InvalidFilter("Filter a structured booking, payment or batch result.")
