"""Store queries shared by the HTTP routes and the MCP tools."""

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Store
from app.routers.utils import apply_store_filters
from app.schemas import (
    CountyListResponse,
    CountyRead,
    StateListResponse,
    StateRead,
    StoreListResponse,
)

RMP_STORE_TYPE = "restaurant_meals_program"
CONVENIENCE_STORE_TYPE = "convenience_store"
GROCERY_STORE_TYPE = "grocery_store"
SUPER_STORE_TYPE = "super_store"
SUPER_MARKET_TYPE = "supermarket"

STATE_NAMES = {
    "AK": "Alaska",
    "AL": "Alabama",
    "AR": "Arkansas",
    "AZ": "Arizona",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DC": "District of Columbia",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "GU": "Guam",
    "HI": "Hawaii",
    "IA": "Iowa",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "MA": "Massachusetts",
    "MD": "Maryland",
    "ME": "Maine",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MO": "Missouri",
    "MS": "Mississippi",
    "MT": "Montana",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "NE": "Nebraska",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NV": "Nevada",
    "NY": "New York",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VA": "Virginia",
    "VI": "U.S. Virgin Islands",
    "VT": "Vermont",
    "WA": "Washington",
    "WI": "Wisconsin",
    "WV": "West Virginia",
    "WY": "Wyoming",
}


def list_states(session: Session, *, rmp_only: bool = False) -> StateListResponse:
    stmt = (
        select(Store.state, func.count().label("store_count"))
        .where(Store.state.is_not(None), Store.state != "")
        .group_by(Store.state)
        .order_by(Store.state)
    )
    if rmp_only:
        stmt = stmt.where(Store.store_type == RMP_STORE_TYPE)
    rows = session.execute(stmt).all()
    items = [
        StateRead(
            state=state,
            name=STATE_NAMES.get(state.upper(), state),
            store_count=store_count,
        )
        for state, store_count in rows
        if state
    ]
    return StateListResponse(total=len(items), items=items)


def list_rmp_counties(session: Session, *, state: str) -> CountyListResponse:
    state_code = state.strip().upper()
    stmt = (
        select(Store.county, func.count().label("store_count"))
        .where(
            Store.store_type == RMP_STORE_TYPE,
            Store.state == state_code,
            Store.county.is_not(None),
            Store.county != "",
        )
        .group_by(Store.county)
        .order_by(Store.county)
    )
    rows = session.execute(stmt).all()
    items = [
        CountyRead(county=county, state=state_code, store_count=store_count)
        for county, store_count in rows
        if county
    ]
    return CountyListResponse(
        state=state_code,
        state_name=STATE_NAMES.get(state_code, state_code),
        total=len(items),
        items=items,
    )



def search_stores(
    session: Session,
    *,
    state: str | None = None,
    city: str | None = None,
    zip_code: str | None = None,
    county: str | None = None,
    store_type: str | Sequence[str] | None = None,
    q: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> StoreListResponse:
    filters = dict(
        state=state,
        city=city,
        zip_code=zip_code,
        county=county,
        store_type=store_type,
        q=q,
    )
    total = (
        session.scalar(
            apply_store_filters(select(func.count()).select_from(Store), **filters)
        )
        or 0
    )
    stores = session.scalars(
        apply_store_filters(select(Store), **filters)
        .order_by(Store.store_name, Store.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return StoreListResponse(total=total, limit=limit, offset=offset, items=stores)


def get_store(
    session: Session, record_id: int, *, store_type: str | None = None
) -> Store | None:
    stmt = select(Store).where(Store.record_id == record_id)
    if store_type is not None:
        stmt = stmt.where(Store.store_type == store_type)
    return session.scalar(stmt)
