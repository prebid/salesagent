"""Read each placed connection once on the caller's unit of work."""

from collections import defaultdict
from collections.abc import Iterable

from src.adapters import decode_connection_config
from src.core.adapter_types import AdServerConnection, Placement
from src.core.database.repositories.connection import ConnectionRepository
from src.core.database.repositories.placement import PlacementRepository
from src.core.database.repositories.uow import MediaBuyUoW


def placed_connections(
    uow: MediaBuyUoW, media_buy_ids: Iterable[str]
) -> list[tuple[AdServerConnection, list[Placement]]]:
    assert uow.placements is not None
    assert uow.connections is not None
    return load_placed_connections(uow.placements, uow.connections, media_buy_ids)


def load_placed_connections(
    placements: PlacementRepository, connections: ConnectionRepository, media_buy_ids: Iterable[str]
) -> list[tuple[AdServerConnection, list[Placement]]]:
    by_connection: dict[str, list[Placement]] = defaultdict(list)
    for media_buy_id in media_buy_ids:
        for placed in placements.list_for_buy(media_buy_id):
            by_connection[placed.connection_id].append(placed)
    return [
        (connections.get_snapshot(connection_id, decode_config=decode_connection_config), booked)
        for connection_id, booked in by_connection.items()
    ]
