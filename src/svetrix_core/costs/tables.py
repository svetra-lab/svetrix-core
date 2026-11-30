"""The packaged NSE index-option rate table (ADR-012), as code so no data file sits in the public repo.

No row is verified yet. See rates.py for what each status means. Edit a row only with a source.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from svetrix_core.costs.rates import RateRow

NSE_INDEX_OPTION_ROWS: tuple[RateRow, ...] = (
    RateRow(
        "brokerage",
        "both",
        "flat_per_order",
        Decimal("20"),
        date(2021, 1, 1),
        None,
        "assumed",
        "Groww pricing page, Futures & Options tab (owner's saved PDF, 2026-11-30)",
        "Groww's current schedule applied to the whole window. Its earlier history is not checked. Rupees per executed order.",
    ),
    RateRow(
        "stt",
        "sell",
        "percent_of_premium",
        Decimal("0.0625"),
        date(2023, 4, 1),
        date(2024, 9, 30),
        "secondary",
        "Business Today and Business Standard reports of the 1 Oct 2024 change (0.0625% to 0.1%)",
        "Start date is the architect's recollection of the Finance Act 2023 change. Confirm from the Act or an NSE circular.",
    ),
    RateRow(
        "stt",
        "sell",
        "percent_of_premium",
        Decimal("0.1"),
        date(2024, 10, 1),
        date(2026, 3, 31),
        "secondary",
        "Business Today and Business Standard reports (1 Oct 2024)",
        "Confirm from the Finance (No. 2) Act 2024 or an NSE circular.",
    ),
    RateRow(
        "stt",
        "sell",
        "percent_of_premium",
        Decimal("0.15"),
        date(2026, 4, 1),
        None,
        "secondary",
        "Budget 2026 reports (Business Today, Business Standard, ICICI Direct) and Groww's pricing page",
        "The enacted Finance Act text was not read. Exercise-of-option STT is a different rate and is not modelled.",
    ),
    RateRow(
        "stamp_duty",
        "buy",
        "percent_of_premium",
        Decimal("0.003"),
        date(2020, 7, 1),
        None,
        "secondary",
        "Groww pricing page (current rate)",
        "Start date is the architect's recollection of the 1 Jul 2020 stamp duty change. Confirm.",
    ),
    RateRow(
        "exchange_txn",
        "both",
        "percent_of_premium",
        Decimal("0.0495"),
        date(2024, 4, 1),
        date(2024, 9, 30),
        "secondary",
        "Zerodha table of NSE equity options charges (0.0495% before 1 Oct 2024)",
        "Start date inferred from NSE's April 2024 revision. Read the NSE circular.",
    ),
    RateRow(
        "exchange_txn",
        "both",
        "percent_of_premium",
        Decimal("0.03503"),
        date(2024, 10, 1),
        None,
        "secondary",
        "NSE circular NSE/FA/64323 (27 Sep 2024) as cited in later NSE circulars; Groww pricing page",
        "NSE circular FA73061 (27 Feb 2026, effective 1 Mar 2026) revised the split between transaction charge and IPFT. The post-March-2026 transaction charge is NOT confirmed. Read the circular.",
    ),
    RateRow(
        "sebi_fee",
        "both",
        "percent_of_premium",
        Decimal("0.0001"),
        date(2021, 1, 1),
        None,
        "assumed",
        "NSE investor page and Groww pricing page (Rs 10 per crore, current)",
        "Current rate applied to the whole window. History not checked.",
    ),
    RateRow(
        "ipft",
        "both",
        "percent_of_premium",
        Decimal("0.0005"),
        date(2021, 1, 1),
        None,
        "assumed",
        "Groww pricing page (current rate)",
        "Current rate applied to the whole window. See NSE circular FA73061 about the March 2026 split change.",
    ),
    RateRow(
        "gst",
        "both",
        "percent_of_charges",
        Decimal("18"),
        date(2017, 7, 1),
        None,
        "secondary",
        "Groww pricing page: 18% GST on brokerage, exchange transaction, SEBI and IPFT charges",
        "Not applied to STT or stamp duty.",
    ),
)
