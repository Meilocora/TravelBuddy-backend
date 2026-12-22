"""Business logic for the user's custom countries. See ``app.services`` for the conventions."""

from countryinfo import CountryInfo

from app.models import CustomCountry
from app.routes.util import safe_countryinfo_attr
from db import db


def is_known_country(name):
    """Whether ``countryinfo`` knows a country of this name (case is ignored)."""
    return name.lower() in CountryInfo().all()


def find_custom_country(user_id, name):
    """Returns the user's custom country with exactly this name, or ``None``."""
    return db.session.execute(
        db.select(CustomCountry).filter_by(name=name, user_id=user_id)
    ).scalars().first()


def create_custom_country(user_id, name):
    """
    Adds a custom country with the details ``countryinfo`` has for it.

    The caller checks first that the country is known and that the user does
    not have it yet. Returns the new country.
    """
    country_info = CountryInfo(name)
    country = CustomCountry(
        name=name,
        currencies=safe_countryinfo_attr(country_info, 'currencies', join=True),
        languages=safe_countryinfo_attr(country_info, 'languages', join=True),
        capital=safe_countryinfo_attr(country_info, 'capital'),
        population=safe_countryinfo_attr(country_info, 'population'),
        region=safe_countryinfo_attr(country_info, 'region'),
        subregion=safe_countryinfo_attr(country_info, 'subregion'),
        wiki_link=safe_countryinfo_attr(country_info, 'wiki'),
        visited=False,
        visum_regulations=None,
        best_time_to_visit=None,
        general_information=None,
        user_id=user_id,
    )
    db.session.add(country)
    db.session.flush()
    return country
