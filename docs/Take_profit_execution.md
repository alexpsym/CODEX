# Take-profit execution in LTT

An entry limit controls the entry price. A TP trigger controls when an exit starts. A sell limit on a long protects the minimum sale price. A buy limit on a short protects the maximum purchase price. The limit can fill in parts or remain unfilled. Fees, funding, and the actual entry still affect profit.

## Bybit linear Demo and Live

* Calculator market and pending limit entries and Trendline entries use the shared Bybit order sender. Attached targets use Full market TP and market SL. The preset on a limit entry activates with the fill. Some market workflows compute levels from actual fill and apply or verify them through position trading-stop. Price R preserves the planned target. Other calculations can move a trigger during validation or fill-based recalculation. Check the broker's accepted target and trigger basis against the plan. LastPrice is the documented entry TP default when the trigger field is omitted.
* Bounce uses a conditional market entry. Its entry trigger source is distinct from its attached TP. The worker creates or amends takeProfit and stopLoss prices and uses Full trading-stop on the owned position where required. A price alone does not request a limit. Existing pending orders retain their native settings.
* Full supports Market only. Partial describes how much of the position a protection pair covers, not a requirement to split profit targets. A paired Partial limit TP can cancel its SL when triggered, even with zero TP fills. This makes it unsafe as a replacement for these brackets. A request for limit execution through the linear Calculator sender is rejected before entry. The ordinary market TP path remains subject to slippage.
* A separate reduce-only close can protect price on an already confirmed position. Reduce-only constrains exposure, not the identity of a later trade on the same side. An order attached before fill cannot safely assume filled quantity. A second asynchronous request after fill can fail, race a stop or replacement, or survive a restart. No detached exits, background repricing or market fallback for an explicitly requested limit have been added.
* Open Orders amends eligible existing prices in place. Pending amendments preserve omitted settings. Eligible full position edits retain the position index, stop and verified trigger source. Partial, limit, ambiguous and trailing protection stay read-only. Cancelling an unfilled entry does not authorize closing an already filled position. Following a partial entry or uncertain acknowledgement, reconcile the actual position, outstanding orders and protection before acting. Never resubmit just because the order disappeared.
* Options use a separate reduce-only limit target path. This is not an attached linear TP/SL bracket.

[Bybit V5 order creation](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Trading stop and binding](https://bybit-exchange.github.io/docs/v5/position/trading-stop) · [Bybit paired TP/SL cancellation example](https://www.bybit.com/en/help-center/article/Take-Profit-and-Stop-Loss?tabIndex=6)

## Forex

OANDA v20 market and limit entries use takeProfitOnFill bound to the opened trade. The native TakeProfitOrder closes at the submitted price or better if filled. Direct off-grid targets are rejected before submission. Net R still uses the fresh risk and conversion check. StopLossOnFill keeps the existing protective behaviour. Check the submitted target after any authorized revaluation.

Pepperstone MT5 Trader attaches TP/SL to the broker order or position. Native TP activation follows the terminal and broker execution rules. A matching symbol and price grid alone cannot establish a price guarantee. A separate opposite pending order can open a position, including after the original closes. Keep native protection. No chart polling or substitute pending exit is used.

[OANDA TakeProfitOrder](https://developer.oanda.com/rest-live-v20/order-df/#TakeProfitOrder) · [MT5 trading principles](https://www.metatrader5.com/en/terminal/help/trading/general_concept) · [Pepperstone exit prices](https://pepperstone.com/en-af/help-and-support/understanding-trading-conditions/do-stop-loss-or-take-profit-orders-guarantee-the-exit-price-for-my-trade/)
