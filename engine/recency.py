"""What "recent" means, measured from today so it never goes stale."""
from datetime import date, timedelta

RECENT_DAYS = 3 * 365


def today() -> date:
    return date.today()


def recent_cutoff() -> str:
    """First day (YYYY-MM-DD) that still counts as recent listening."""
    return (today() - timedelta(days=RECENT_DAYS)).isoformat()


def fresh_release_year() -> int:
    """Oldest release year shown under Fresh Releases."""
    return today().year - 3
