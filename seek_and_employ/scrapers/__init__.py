"""Importing a scraper module registers it. Add new platform modules here."""

from . import adp, avature, gcjobs, ibm, lever, successfactors, taleo, ukg, workday  # noqa: F401
from .base import REGISTRY, BaseScraper, make_scraper  # noqa: F401
