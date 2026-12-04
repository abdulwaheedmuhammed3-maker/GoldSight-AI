/** Displays the transaction-cost inputs used by historical research. */
export default function CostAssumptionNotice({ commission, slippage }: {
  commission: string
  slippage: string
}) {
  return (
    <details className="backtest-cost-details">
      <summary>Modeled execution costs</summary>
      <p>Commission: {commission} R · Slippage per side: {slippage} price units.</p>
    </details>
  )
}
