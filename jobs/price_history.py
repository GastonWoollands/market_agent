"""How far back every price job reads.

One window for all of them: Yahoo rewrites past closes after a split, so a job with a shorter
window would leave the older part on the old basis.
"""

from datetime import timedelta

PRICE_YEARS = 10
# A complete run averages at least this many bars per name (young listings have fewer).
FULL_RUN_BARS = int(0.7 * 252 * PRICE_YEARS)
CHART_RANGE = f"{PRICE_YEARS}y"
# The part that is certainly rewritten on every run, a few days short of the window.
REFRESHED = timedelta(days=PRICE_YEARS * 365 - 5)
