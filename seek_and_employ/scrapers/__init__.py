"""Importing a scraper module registers it. Add new platform modules here."""

from . import (  # noqa: F401
    adp,
    adzuna,
    ashby,
    avature,
    dayforce,
    gcjobs,
    greenhouse,
    ibm,
    indeed,
    jobbank,
    lever,
    oracle_hcm,
    smartrecruiters,
    successfactors,
    taleo,
    ukg,
    workday,
)
from .base import REGISTRY, BaseScraper, make_scraper  # noqa: F401
