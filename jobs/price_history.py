"""How far back every price job reads.

One window for all of them: Yahoo rewrites past closes after a split, so a job with a shorter
window would leave the older part on the old basis.
"""

from datetime import timedelta

PRICE_YEARS = 10
CHART_RANGE = f"{PRICE_YEARS}y"
# The part that is certainly rewritten on every run, a few days short of the window.
REFRESHED = timedelta(days=PRICE_YEARS * 365 - 5)
