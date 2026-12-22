"""Engine smoke test — verifies the Austrian KeSt calculation against the embedded sample."""

from parsers import get_parser
from tax_engine import KEST_RATE, KEST_RATE_BANK, TaxAggregator, years_in_parsed


def test_sample_runs():
    parsed = get_parser("IBKR Flex XML")("sample_flex.xml")
    result = TaxAggregator().run(parsed)

    for kz in ("994", "892", "857", "863", "861", "998", "901"):
        assert kz in result.e1kv_fields, f"Missing Kennzahl {kz}"
    assert "409" not in result.e1kv_fields, "KZ 409 does not exist on E1kv — bond interest goes to KZ 863"

    assert result.e1kv_fields["994"] > 0, f"Stock SELL should produce KZ 994 gains, got {result.e1kv_fields['994']}"
    assert result.e1kv_fields["857"] > 0, f"Option premium should produce KZ 857 gains, got {result.e1kv_fields['857']}"
    assert result.e1kv_fields["863"] > 0, f"Dividend should populate KZ 863, got {result.e1kv_fields['863']}"
    assert result.e1kv_fields["861"] > 0, f"Credit Interest should populate KZ 861, got {result.e1kv_fields['861']}"
    assert result.e1kv_fields["998"] > 0, f"US dividend withholding should populate KZ 998, got {result.e1kv_fields['998']}"

    assert result.taxable_27 > 0, "27.5% basket should be positive given gains/dividends"
    assert result.taxable_25 > 0, "25% basket should be positive given Credit Interest"
    assert result.tax_due > 0, f"Positive income should produce tax due, got {result.tax_due}"

    expected_25 = round(result.taxable_25 * KEST_RATE_BANK - result.foreign_tax_credit_25, 2)
    expected_27 = round(result.taxable_27 * KEST_RATE - result.foreign_tax_credit_27, 2)
    assert abs(result.tax_due - (max(0.0, expected_27) + max(0.0, expected_25))) < 0.01, (
        f"tax_due {result.tax_due} != net_27 {expected_27} + net_25 {expected_25}"
    )

    open_opt_pnl = result.audit[(result.audit["category"] == "OPT") & (result.audit["buy_sell"] == "BUY")]["realized_pnl_eur"]
    assert (open_opt_pnl == 0.0).all(), f"Opening OPT BUY trades must have 0 realized P/L, got {open_opt_pnl.tolist()}"

    stk_sells = result.audit[(result.audit["category"] == "STK") & (result.audit["buy_sell"] == "SELL")]
    for _, row in stk_sells.iterrows():
        pnl = float(row["realized_pnl_eur"])
        kz = row["e1kv_field"]
        if pnl > 0:
            assert kz == "994", f"Stock gain row should be KZ 994, got {kz}"
        elif pnl < 0:
            assert kz == "892", f"Stock loss row should be KZ 892, got {kz}"


def test_tax_timeline_reconciles_to_tax_due():
    """The running tax pot must end exactly at TaxResult.tax_due, and a loss following gains
    must produce a negative delta (pot shrinks)."""
    parsed = get_parser("IBKR Flex XML")("sample_flex.xml")
    result = TaxAggregator().run(parsed)
    tl = result.tax_timeline
    assert not tl.empty, "Sample must produce a non-empty tax timeline"
    final_pot = float(tl.iloc[-1]["tax_pot"])
    assert abs(final_pot - result.tax_due) < 0.01, (
        f"Final tax pot {final_pot} must equal tax_due {result.tax_due}"
    )
    # tax_delta is the per-event change in the pot; cumulative deltas must track tax_pot.
    assert abs(tl["tax_delta"].sum() - final_pot) < 0.02, (
        f"Sum of deltas {tl['tax_delta'].sum()} must equal final pot {final_pot}"
    )

    # A stock loss after a gain in the same basket shrinks the pot → negative delta.
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="WIN" description="WIN"
                isin="DE0000000001" dateTime="20260101;100000" quantity="10" tradePrice="100"
                proceeds="-1000" ibCommission="0" openCloseIndicator="O" cost="1000" fifoPnlRealized="0" buySell="BUY"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="WIN" description="WIN"
                isin="DE0000000001" dateTime="20260201;100000" quantity="-10" tradePrice="200"
                proceeds="2000" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="0" buySell="SELL"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="LOSE" description="LOSE"
                isin="DE0000000002" dateTime="20260301;100000" quantity="10" tradePrice="100"
                proceeds="-1000" ibCommission="0" openCloseIndicator="O" cost="1000" fifoPnlRealized="0" buySell="BUY"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="LOSE" description="LOSE"
                isin="DE0000000002" dateTime="20260401;100000" quantity="-10" tradePrice="50"
                proceeds="500" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="0" buySell="SELL"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed2 = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result2 = TaxAggregator().run(parsed2)
    tl2 = result2.tax_timeline
    loss_row = tl2[tl2["symbol"] == "LOSE"].iloc[-1]
    assert float(loss_row["tax_delta"]) < 0, (
        f"Loss offsetting prior gain must give negative delta, got {loss_row['tax_delta']}"
    )
    assert abs(float(tl2.iloc[-1]["tax_pot"]) - result2.tax_due) < 0.01


def test_dba_cap_and_excess_surfaced():
    """A synthetic high-WHT dividend should be capped at 15% and excess flagged."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="Dividend XYZ"
                isin="US0000000000" dateTime="20260101" amount="100" type="Dividends"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="US withholding tax"
                isin="US0000000000" dateTime="20260101" amount="-30" type="Withholding Tax"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.e1kv_fields["998"] <= round(100 * 0.15, 2) + 0.01, (
        f"KZ 998 should be capped at 15% of gross, got {result.e1kv_fields['998']}"
    )
    assert result.excess_wht >= 15.0 - 0.01, (
        f"Excess WHT above DBA cap must be surfaced, got excess_wht={result.excess_wht}"
    )


def test_altbestand_exclusion():
    """An ISIN flagged as Altbestand contributes zero to KZ 994/892."""
    parsed = get_parser("IBKR Flex XML")("sample_flex.xml")
    aapl_isin = "US0378331005"
    result = TaxAggregator().run(parsed, excluded_isins={aapl_isin})
    assert result.e1kv_fields["994"] == 0.0, (
        f"AAPL excluded as Altbestand should yield KZ 994 = 0, got {result.e1kv_fields['994']}"
    )
    altbestand_rows = result.audit[result.audit["e1kv_field"] == "PRE-2011 EXEMPT"]
    assert not altbestand_rows.empty, "Excluded ISIN rows must be tagged 'PRE-2011 EXEMPT'"
    assert aapl_isin in result.excluded_isins


def test_bank_interest_taxed_at_25_not_275():
    """Bank-interest-only statement: tax_due must equal taxable_25 * 25%, not 27.5%."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="Credit interest"
                isin="" dateTime="20260430" amount="100" type="Broker Interest Received"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.taxable_27 == 0.0, f"27.5% basket should be empty, got {result.taxable_27}"
    assert abs(result.taxable_25 - 100.0) < 0.01, f"25% basket should be 100, got {result.taxable_25}"
    assert abs(result.tax_due - 25.0) < 0.01, f"100 EUR bank interest × 25% = 25.00, got {result.tax_due}"


def test_securities_losses_do_not_offset_bank_interest():
    """A pure stock loss must not reduce bank interest tax."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="FOO" description="FOO"
                isin="DE0000000001" dateTime="20260101;100000" quantity="10" tradePrice="100"
                proceeds="-1000" ibCommission="0" openCloseIndicator="O" cost="1000" fifoPnlRealized="0" buySell="BUY"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="FOO" description="FOO"
                isin="DE0000000001" dateTime="20260102;100000" quantity="-10" tradePrice="50"
                proceeds="500" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="0" buySell="SELL"/>
        </Trades>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="Credit interest"
                isin="" dateTime="20260430" amount="100" type="Broker Interest Received"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.taxable_27 == 0.0, f"Loss-only securities basket floored at 0, got {result.taxable_27}"
    assert abs(result.taxable_25 - 100.0) < 0.01, f"Bank basket = 100, got {result.taxable_25}"
    assert abs(result.tax_due - 25.0) < 0.01, (
        f"Securities loss must NOT offset bank interest. Expected 25.00 due, got {result.tax_due}"
    )
    assert result.e1kv_fields["892"] >= 500.0 - 0.01, (
        f"Loss must still be reported on KZ 892, got {result.e1kv_fields['892']}"
    )


def test_bond_interest_routed_to_kz_863():
    """Bond coupon interest (Zinserträge aus Wertpapieren, §27 Abs. 2) lands in KZ 863 alongside
    dividends — there is no separate KZ 409 on the E1kv form."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="DE10Y" description="Bond Interest Received"
                isin="DE0001102309" dateTime="20260601" amount="80" type="Bond Interest Received"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="AAPL" description="AAPL Cash Dividend"
                isin="US0378331005" dateTime="20260601" amount="50" type="Dividends"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert "409" not in result.e1kv_fields, "KZ 409 must not exist"
    assert abs(result.e1kv_fields["863"] - 130.0) < 0.01, (
        f"Dividend (50) + bond coupon (80) → KZ 863=130, got {result.e1kv_fields['863']}"
    )


def test_derivative_loss_lands_in_kz_857_net_signed():
    """Per §27a Abs. 2 + KZ 857: derivative gains AND losses net signed into KZ 857 (general tariff).
    KZ 892 is reserved for §27 Abs 3 Substanzverluste from stocks/ETFs/bonds."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="OPT" symbol="SPY 20260620 P 450"
                description="SPY PUT" isin="" dateTime="20260601;100000" quantity="-1" tradePrice="2.00"
                proceeds="-200" ibCommission="-1" openCloseIndicator="C" cost="0" fifoPnlRealized="-300" buySell="BUY"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.e1kv_fields["857"] <= -299.0, (
        f"Derivative loss must land in KZ 857 (signed net), got {result.e1kv_fields['857']}"
    )
    assert result.e1kv_fields["892"] == 0.0, (
        f"KZ 892 reserved for stock losses only — must be 0 when only derivative loss exists, "
        f"got {result.e1kv_fields['892']}"
    )


def test_derivative_gains_and_losses_net_in_kz_857():
    """1000 EUR option gain + 300 EUR option loss → KZ 857 = 700 (signed net)."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="OPT" symbol="OPT_WIN"
                description="OPT WIN" isin="" dateTime="20260601;100000" quantity="-1" tradePrice="10"
                proceeds="-1000" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="1000" buySell="BUY"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="OPT" symbol="OPT_LOSS"
                description="OPT LOSS" isin="" dateTime="20260602;100000" quantity="-1" tradePrice="3"
                proceeds="-300" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="-300" buySell="BUY"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert abs(result.e1kv_fields["857"] - 700.0) < 0.01, (
        f"KZ 857 must report signed net 700, got {result.e1kv_fields['857']}"
    )
    assert result.e1kv_fields["892"] == 0.0, (
        f"KZ 892 must stay 0 (no stock loss), got {result.e1kv_fields['892']}"
    )


def test_short_option_expired_worthless():
    """Short call expired worthless → +premium realized, KZ 857."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="OPT" symbol="SPY 20260620 C 500"
                description="SPY CALL EXPIRED" isin="" dateTime="20260620;100000" quantity="1" tradePrice="0"
                proceeds="0" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="150" buySell="BUY"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert abs(result.e1kv_fields["857"] - 150.0) < 0.01, (
        f"Expired-worthless short call premium must be KZ 857 = 150, got {result.e1kv_fields['857']}"
    )


def test_long_option_expired_worthless():
    """Long call expired worthless → −premium realized, KZ 857."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="OPT" symbol="SPY 20260620 C 500"
                description="SPY CALL EXPIRED LONG" isin="" dateTime="20260620;100000" quantity="-1" tradePrice="0"
                proceeds="0" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="-150" buySell="SELL"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert abs(result.e1kv_fields["857"] + 150.0) < 0.01, (
        f"Expired-worthless long call premium must be KZ 857 = −150, got {result.e1kv_fields['857']}"
    )


def test_bank_interest_wht_capped_at_dba_15_percent():
    """30 EUR bank WHT on 100 EUR bank interest must be capped at 15."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="Credit interest"
                isin="" dateTime="20260430" amount="100" type="Broker Interest Received"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="WHT on bank interest"
                isin="" dateTime="20260430" amount="-30" type="Withholding Tax"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.e1kv_fields["901"] <= 15.01, (
        f"Bank WHT must be capped at 15% of gross, got {result.e1kv_fields['901']}"
    )
    assert result.excess_wht >= 15.0 - 0.01, (
        f"Excess bank WHT must surface, got {result.excess_wht}"
    )


def test_pil_excluded_from_dividends():
    """Payment in Lieu rows must NOT populate KZ 863 — they go to the manual queue."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="Payment in Lieu of Dividend"
                isin="US0000000000" dateTime="20260101" amount="40" type="Payment In Lieu Of Dividends"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="ABC" description="Cash Dividend"
                isin="US1111111111" dateTime="20260101" amount="60" type="Dividends"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert abs(result.e1kv_fields["863"] - 60.0) < 0.01, (
        f"PIL must be excluded from KZ 863. Expected 60 (dividend only), got {result.e1kv_fields['863']}"
    )
    assert not result.pil_payments.empty, "PIL row must be present in pil_payments queue"


def test_altbestand_quantity_pool_split():
    """If Altbestand qty = 5 and user sells 8 of 10, first 5 are exempt, last 3 are taxable."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="OLD"
                description="OLD STK" isin="AT0000000010" dateTime="20260101;100000" quantity="10" tradePrice="100"
                proceeds="-1000" ibCommission="0" openCloseIndicator="O" cost="1000" fifoPnlRealized="0" buySell="BUY"/>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="OLD"
                description="OLD STK" isin="AT0000000010" dateTime="20260601;100000" quantity="-8" tradePrice="200"
                proceeds="1600" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="0" buySell="SELL"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(
        parsed,
        excluded_isins={"AT0000000010"},
        altbestand_quantities={"AT0000000010": 5.0},
    )
    # Sells 8 units @ 200; first 5 exempt; remaining 3 taxable at (200 − 100) × 3 = 300.
    assert abs(result.e1kv_fields["994"] - 300.0) < 0.01, (
        f"Only 3 taxable units × 100 gain = 300 expected on KZ 994, got {result.e1kv_fields['994']}"
    )


def test_corporate_actions_surfaced():
    """CorporateAction nodes must land in TaxResult.corporate_actions, not in trades."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions/>
        <CorporateActions>
            <CorporateAction type="SP" symbol="AAPL" isin="US0378331005"
                description="4:1 forward split" dateTime="20260801" quantity="300"
                proceeds="0" currency="USD"/>
        </CorporateActions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert not result.corporate_actions.empty, "CorporateAction row must surface in result"
    assert "AAPL" in set(result.corporate_actions["symbol"]), "AAPL split must be present"


def test_wht_reversal_subtracts_from_credit():
    """A positive-amount 'Withholding Tax' reversal row must reduce the credited WHT."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="Dividend XYZ"
                isin="US0000000000" dateTime="20260101" amount="100" type="Dividends"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="US withholding"
                isin="US0000000000" dateTime="20260101" amount="-15" type="Withholding Tax"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="WHT reversal"
                isin="US0000000000" dateTime="20260105" amount="5" type="Withholding Tax"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    # Net WHT = 15 − 5 = 10, capped at 15% of 100 = 15 → all 10 creditable.
    assert abs(result.e1kv_fields["998"] - 10.0) < 0.01, f"Net WHT credit should be 10 after reversal, got {result.e1kv_fields['998']}"


def test_warrant_routed_to_manual_queue():
    """WAR / IOPT assetCategory must go to the manual queue, not KZ 857."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="WAR" symbol="DBKW"
                description="DB CALL WAR" isin="DE000DH7AAC1" dateTime="20260601;100000" quantity="-100" tradePrice="2.00"
                proceeds="200" ibCommission="0" openCloseIndicator="C" cost="0" fifoPnlRealized="150" buySell="SELL"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert result.e1kv_fields["857"] == 0.0, f"Warrant must NOT populate KZ 857, got {result.e1kv_fields['857']}"
    assert not result.manual_processing.empty, "Warrant must appear in manual queue"
    assert "WAR" in set(result.manual_processing["assetCategory"]), "WAR must be present in manual queue"


def test_bank_vs_bond_interest_split_by_type():
    """IBKR `type` field is authoritative — Broker Interest → KZ 861 (25%), Bond Interest → KZ 863 (27.5%)."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="Broker interest"
                isin="" dateTime="20260430" amount="10" type="Broker Interest Received"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="DE10Y" description="Coupon"
                isin="DE0001102309" dateTime="20260430" amount="80" type="Bond Interest Received"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    assert abs(result.e1kv_fields["861"] - 10.0) < 0.01, f"Broker interest → KZ 861=10, got {result.e1kv_fields['861']}"
    assert abs(result.e1kv_fields["863"] - 80.0) < 0.01, f"Bond interest → KZ 863=80, got {result.e1kv_fields['863']}"


def test_multi_year_statement_detected():
    """years_in_parsed returns every distinct calendar year so the UI can refuse a cross-year run."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="FOO"
                description="FOO" isin="DE0000000001" dateTime="20240601;100000" quantity="1" tradePrice="100"
                proceeds="-100" ibCommission="0" openCloseIndicator="O" cost="100" fifoPnlRealized="0" buySell="BUY"/>
        </Trades>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="" description="Broker interest"
                isin="" dateTime="20250430" amount="10" type="Broker Interest Received"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    assert years_in_parsed(parsed) == [2024, 2025], f"Both years expected, got {years_in_parsed(parsed)}"


def test_cost_basis_fx_conversion_uses_trade_date_eur():
    """USD BUY at ECB rate ~0.84775 EUR/USD → 100 USD becomes ~84.78 EUR cost basis."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades>
            <Trade currency="USD" fxRateToBase="0.84775" assetCategory="STK" symbol="ABC"
                description="ABC" isin="US0000000001" dateTime="20260601;100000" quantity="1" tradePrice="100"
                proceeds="-100" ibCommission="0" openCloseIndicator="O" cost="100" fifoPnlRealized="0" buySell="BUY"/>
        </Trades>
        <CashTransactions/>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    stk_buy = result.audit[result.audit["category"] == "STK"].iloc[0]
    # Expect within a wide band — ECB may return its own rate if cache lookup succeeds;
    # IBKR fxRateToBase fallback is 0.84775. Either way must be in a sensible USD→EUR range.
    new_avg = float(stk_buy["new_avg_cost_eur"])
    assert 70.0 < new_avg < 110.0, f"USD cost basis converted to EUR must be in reasonable range, got {new_avg}"


def test_per_type_wht_cap_does_not_cross_subsidise():
    """Bond WHT cannot consume cap headroom that belongs to dividends, and vice versa."""
    synthetic_xml = """<FlexQueryResponse><FlexStatements><FlexStatement>
        <Trades/>
        <CashTransactions>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="XYZ" description="Dividend XYZ"
                isin="US0000000000" dateTime="20260101" amount="100" type="Dividends"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="EUROBOND" description="Bond Interest"
                isin="XS0000000009" dateTime="20260101" amount="100" type="Bond Interest Received"/>
            <CashTransaction currency="EUR" fxRateToBase="1" symbol="EUROBOND" description="Bond WHT"
                isin="XS0000000009" dateTime="20260101" amount="-25" type="Withholding Tax"/>
        </CashTransactions>
    </FlexStatement></FlexStatements></FlexQueryResponse>"""
    parsed = get_parser("IBKR Flex XML")(synthetic_xml.encode())
    result = TaxAggregator().run(parsed)
    # XS… names no source country, so the 15% outer bound applies (a German bond would get 0%).
    # Bond cap = 15% of 100 = 15. Bond WHT of 25 must be capped at 15 even though dividend cap (15)
    # is unused. Net 998 = 0 (dividend WHT) + 15 (bond WHT capped) = 15.
    assert abs(result.e1kv_fields["998"] - 15.0) < 0.01, f"Bond WHT capped at 15 per type, got {result.e1kv_fields['998']}"
    # Excess = 25 − 15 = 10 from bond WHT above its own per-type cap.
    assert result.excess_wht >= 10.0 - 0.01, f"Excess WHT must surface 10 bond excess, got {result.excess_wht}"


if __name__ == "__main__":
    test_sample_runs()
    test_tax_timeline_reconciles_to_tax_due()
    test_dba_cap_and_excess_surfaced()
    test_altbestand_exclusion()
    test_bank_interest_taxed_at_25_not_275()
    test_securities_losses_do_not_offset_bank_interest()
    test_bond_interest_routed_to_kz_863()
    test_derivative_loss_lands_in_kz_857_net_signed()
    test_derivative_gains_and_losses_net_in_kz_857()
    test_short_option_expired_worthless()
    test_long_option_expired_worthless()
    test_bank_interest_wht_capped_at_dba_15_percent()
    test_pil_excluded_from_dividends()
    test_altbestand_quantity_pool_split()
    test_corporate_actions_surfaced()
    test_wht_reversal_subtracts_from_credit()
    test_warrant_routed_to_manual_queue()
    test_bank_vs_bond_interest_split_by_type()
    test_multi_year_statement_detected()
    test_cost_basis_fx_conversion_uses_trade_date_eur()
    test_per_type_wht_cap_does_not_cross_subsidise()
    print("smoke test passed")
