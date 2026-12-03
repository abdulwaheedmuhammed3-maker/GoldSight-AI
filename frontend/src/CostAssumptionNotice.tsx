/**
 * Makes omitted transaction costs explicit in historical research screens.
 * User-entered values are estimates, not broker-calibrated historical fills.
 */
export default function CostAssumptionNotice({ commission, slippage }: {
  commission: string
  slippage: string
}) {
  const commissionIsZero = Number(commission) === 0
  const slippageIsZero = Number(slippage) === 0
  const incomplete = commissionIsZero || slippageIsZero

  return (
    <details className="backtest-cost-details">
      <summary>Execution cost assumptions</summary>
      <p>
        {incomplete
          ? `Commission: ${commissionIsZero ? '0 (excluded)' : commission + ' R'} · Slippage/side: ${slippageIsZero ? '0 (excluded)' : slippage}. Add your broker's costs for a more representative estimate.`
          : `Commission: ${commission} R · Slippage/side: ${slippage} price units. These are estimates, not historical broker fills.`}
      </p>
    </details>
  )
}
