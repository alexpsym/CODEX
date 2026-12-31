# Take-profit execution in LTT

An entry limit controls the entry price. A TP trigger controls when an exit starts. A sell limit on a long protects the minimum sale price. A buy limit on a short protects the maximum purchase price. The limit can fill in parts or remain unfilled. Fees, funding, and the actual entry still affect profit.

## Bybit linear Demo and Live

* New linear Calculator (market and limit), Trendline and Bounce entries with a target require a flat, clear position leg. The entry carries a Full market SL. The target is a separate opposite-side GTC reduce-only limit for confirmed exposure. No market TP fallback. Existing trades retain their previous protection. Do not open another trade or manage unrelated orders on the same leg during setup.
* Keep LTT running through the last entry fill. While the entry is pending, a stop-only interval is possible on fill. Watch the individual row in Dashboard Open Orders and Positions. Only the verified SL & TP confirmation applies to that trade. Check other positions, pending entries, expiring orders and armed strategies individually before closing LTT. If verification expires, refresh. For action required, inspect position, native stop, target and entry remainder at Bybit before further action. Do not submit again on a timeout.
* The local exit ledger records the exact entry link, account profile, position index, approved levels, intended target link and writes before sending. Preserve render/data/linear_exits.sqlite3 across restarts. Recovery reads Bybit before retries. Unknown ownership, replacement fills, conflicting exits and ambiguous edits require inspection. No automatic replacement of a cancelled or completed limit. An entry left partially filled still requires LTT. Entry fills beyond the available execution proof window can require manual reconciliation.
* Edit a verified position's TP in the position row to amend the identified limit, or SL to update the native market stop. Edits on pending limits save the intended target for later fills. Confirm the refreshed broker status again after any change. A partial target leaves the rest on the exchange. Before reusing that leg check both the old reduce-only order and any entry remainder are gone.
* The exchange holds both confirmed orders. The limit may remain unfilled and the stop can still execute at market. A market stop can slip. An entry reaching its target during setup can miss that fill. Neither the price bound nor attached stop assures net profit.
* Options use a separate reduce-only limit target path. This is not an attached linear TP/SL bracket.

[Bybit V5 order creation](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Trading stop and binding](https://bybit-exchange.github.io/docs/v5/position/trading-stop) · [Bybit paired TP/SL cancellation example](https://www.bybit.com/en/help-center/article/Take-Profit-and-Stop-Loss?tabIndex=6)

## Forex

OANDA v20 market and limit entries use takeProfitOnFill bound to the opened trade. The native TakeProfitOrder closes at the submitted price or better if filled. Direct off-grid targets are rejected before submission. Net R still uses the fresh risk and conversion check. StopLossOnFill keeps the existing protective behaviour. Check the submitted target after any authorized revaluation.

Pepperstone MT5 Trader attaches TP/SL to the broker order or position. Native TP activation follows the terminal and broker execution rules. A matching symbol and price grid alone cannot establish a price guarantee. A separate opposite pending order can open a position, including after the original closes. Keep native protection. No chart polling or substitute pending exit is used.

[OANDA TakeProfitOrder](https://developer.oanda.com/rest-live-v20/order-df/#TakeProfitOrder) · [MT5 trading principles](https://www.metatrader5.com/en/terminal/help/trading/general_concept) · [Pepperstone exit prices](https://pepperstone.com/en-af/help-and-support/understanding-trading-conditions/do-stop-loss-or-take-profit-orders-guarantee-the-exit-price-for-my-trade/)
