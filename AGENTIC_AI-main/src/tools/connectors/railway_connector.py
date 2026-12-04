"""
DOTS Railway Booking Tool Connector registered in ToolRegistry as 'railway'.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from src.agents.specialized.dots_railway import (
    DotsRailwayManager,
    dots_railway_manager,
    search_stations,
)
from src.tools.base_tool import BaseTool, ToolSchema


class RailwayConnector(BaseTool):
    name = "railway"
    schema = ToolSchema(
        input_fields=[
            "operation",
            "command",
            "booking_id",
            "origin",
            "destination",
            "journey_date",
            "travel_class",
            "quota",
            "passengers",
            "payment_mode",
            "auto_debit",
            "max_budget_limit",
            "approved",
            "query",
        ],
        output_fields=[
            "status",
            "booking",
            "bookings",
            "stations",
            "vault",
            "summary",
            "confirmation",
        ],
    )

    def __init__(self, manager: Optional[DotsRailwayManager] = None):
        self.manager = manager or dots_railway_manager

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        op = str(args.get("operation") or ("plan" if args.get("command") else "list")).strip().lower()

        if op == "stations":
            stations = search_stations(str(args.get("query") or ""))
            return {
                "status": "ok",
                "stations": stations,
                "confirmation": f"Matched {len(stations)} station(s).",
            }

        if op == "get_vault":
            return {"status": "ok", "vault": self.manager.vault.get(), "confirmation": "Vault loaded."}

        if op == "save_vault":
            updated = self.manager.vault.update(dict(args.get("vault") or args))
            return {"status": "saved", "vault": updated, "confirmation": "Vault updated."}

        if op == "list":
            items = self.manager.list_bookings()
            return {"status": "ok", "bookings": items, "confirmation": f"{len(items)} booking job(s)."}

        if op == "get":
            bid = str(args.get("booking_id") or "").strip()
            job = self.manager.get_booking(bid)
            if not job:
                raise KeyError(f"Booking '{bid}' not found.")
            return {"status": job.status, "booking": job.to_dict(), "summary": job.format_confirmation_summary()}

        if op in ("plan", "create", "schedule"):
            job = self.manager.plan_and_create(
                command=str(args.get("command") or ""),
                origin=args.get("origin"),
                destination=args.get("destination"),
                journey_date=args.get("journey_date"),
                travel_class=args.get("travel_class"),
                quota=args.get("quota"),
                preferred_trains=args.get("preferred_trains"),
                passengers=args.get("passengers"),
                payment_mode=args.get("payment_mode"),
                auto_debit=args.get("auto_debit"),
                max_budget_limit=args.get("max_budget_limit"),
                confirm_berths_only=args.get("confirm_berths_only"),
                require_captcha_handoff=bool(args.get("require_captcha_handoff", True)),
                user_email=args.get("user_email"),
            )
            return {
                "status": job.status,
                "booking": job.to_dict(),
                "summary": job.format_confirmation_summary(),
                "confirmation": f"Railway job {job.booking_id} status: {job.status}.",
            }

        bid = str(args.get("booking_id") or "").strip()
        if not bid:
            raise ValueError(f"'booking_id' is required for operation '{op}'.")

        if op == "pre_warm":
            job = self.manager.pre_warm(bid)
        elif op == "execute":
            job = self.manager.execute_booking_window(
                bid,
                surge_multiplier=float(args.get("surge_multiplier") or 1.0),
            )
        elif op == "confirm_captcha":
            job = self.manager.complete_captcha_handoff(bid)
        elif op == "authorize_payment":
            job = self.manager.authorize_payment(bid, approved=bool(args.get("approved", True)))
        elif op == "cancel":
            job = self.manager.cancel_booking(bid)
        else:
            raise ValueError(f"Unsupported railway operation '{op}'.")

        return {
            "status": job.status,
            "booking": job.to_dict(),
            "summary": job.format_confirmation_summary(),
            "confirmation": f"Railway job {job.booking_id} updated to {job.status}.",
        }
