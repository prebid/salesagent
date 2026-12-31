"""Page the caller's freshly authorized get_products results."""

import base64
import hashlib
import hmac
import json

from adcp.types import BuyingMode, PaginationRequest, PaginationResponse
from cryptography.fernet import Fernet, InvalidToken

from src.core.config import get_settings
from src.core.exceptions import AdCPValidationError
from src.core.idempotency_canonical import canonical_request_hash
from src.core.resolved_identity import PublicIdentity
from src.core.schemas import GetProductsRequest, Product


def _ranked_page(
    products: list[Product], cursor: str | None, limit: int, scope: bytes
) -> tuple[list[Product], PaginationResponse]:
    """Carry just the remaining IDs and explanations, never cached prices or permissions.

    Bind the authenticated ciphertext to this tenant, principal and query with a
    purpose-specific key. Workers share ENCRYPTION_KEY in a configured deployment.
    """
    settings = get_settings()
    secret = settings.auth.encryption_key or settings.runtime.flask_secret_key
    key = hmac.digest(secret.encode(), b"get_products/ranked/v1:" + scope, "sha256")
    cipher = Fernet(base64.urlsafe_b64encode(key))
    returned = 0
    if cursor is not None:
        try:
            returned, remaining = json.loads(cipher.decrypt(cursor.encode()))
        except InvalidToken as exc:
            raise AdCPValidationError(field="pagination.cursor") from exc
        visible = {product.product_id: product for product in products}
        products = []
        for product_id, reason in remaining:
            if product_id in visible:
                product = visible[product_id]
                product.brief_relevance = reason
                products.append(product)

    items = products[:limit]
    next_cursor = None
    if len(products) > limit:
        rest = [(product.product_id, product.brief_relevance) for product in products[limit:]]
        next_cursor = cipher.encrypt(json.dumps([returned + limit, rest]).encode()).decode()
    return items, PaginationResponse(
        has_more=next_cursor is not None, cursor=next_cursor, total_count=returned + len(products)
    )


def product_page(
    products: list[Product], req: GetProductsRequest, identity: PublicIdentity, *, ranked: bool
) -> tuple[list[Product], PaginationResponse | None]:
    """Walk the visible, ordered feed. Preserve unpaginated brief discovery.

    Catalog order is deterministic, so a digest of the returned prefix is
    enough. AI ranking needs the original selection and reasons even when
    the provider subsequently fails. Both paths accept a different page size.
    """
    if req.pagination is None and req.buying_mode != BuyingMode.wholesale:
        return products, None
    page = req.pagination or PaginationRequest()
    limit = page.max_results or 50  # core/pagination-request.json default
    # Page size, continuation and per-call metadata do not change what the
    # seller is asked to return. The shared canonicalizer excludes idempotency keys.
    query = req.model_copy(update={"pagination": None, "context": None, "push_notification_config": None})
    scope = json.dumps([identity.tenant.tenant_id, identity.principal_id, canonical_request_hash(query)]).encode()
    if ranked:
        return _ranked_page(products, page.cursor, limit, scope)
    prefix = hashlib.sha256(scope)

    def advance(product: Product) -> None:
        prefix.update(b"\n")
        prefix.update(json.dumps(product.product_id).encode())

    start = 0
    if page.cursor is not None:
        for offset, product in enumerate(products, 1):
            advance(product)
            if prefix.hexdigest() == page.cursor:
                start = offset
                break
        else:
            raise AdCPValidationError(field="pagination.cursor")

    items = products[start : start + limit]
    has_more = start + len(items) < len(products)
    if has_more:
        for product in items:
            advance(product)
    return items, PaginationResponse(
        has_more=has_more,
        cursor=prefix.hexdigest() if has_more else None,
        total_count=len(products),
    )
