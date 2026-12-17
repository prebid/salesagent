"""GAM macro substitution utilities.

Maps AdCP universal macros to GAM-specific macros in tracking URLs.

GAM uses multiple macro formats:
- %%MACRO%% - Standard tracking macros
- ${MACRO} - GDPR/TCF macros
- %macro! - Expand macros (for IDs)

See:
- AdCP macros: https://docs.adcontextprotocol.org/docs/creative/universal-macros
- GAM macros: https://support.google.com/admanager/answer/2376981
"""

from __future__ import annotations

import logging

from adcp.types.domains.core.macro_resolution_capability import (
    MacroProcessingCapability as LibraryMacroProcessingCapability,
)

logger = logging.getLogger(__name__)


# AdCP Universal Macro -> GAM Macro mapping
# Based on official GAM docs: https://support.google.com/admanager/answer/2376981
#
# None means no GAM equivalent - macro will pass through unchanged.
#
ADCP_TO_GAM_MACRO_MAP: dict[str, str | None] = {
    # ==========================================================================
    # Common Macros
    # ==========================================================================
    "{MEDIA_BUY_ID}": "%ebuy!",  # GAM Order ID
    "{PACKAGE_ID}": "%eaid!",  # GAM Line Item ID
    "{CREATIVE_ID}": "%ecid!",  # GAM Creative ID
    "{CACHEBUSTER}": "%%CACHEBUSTER%%",
    "{TIMESTAMP}": None,  # Not in GAM docs (use CACHEBUSTER for cache-busting)
    "{CLICK_URL}": "%%CLICK_URL_ESC%%",
    "{CLICK_URL_UNESC}": "%%CLICK_URL_UNESC%%",
    # ==========================================================================
    # Privacy & Compliance Macros
    # ==========================================================================
    "{GDPR}": "${GDPR}",
    "{GDPR_CONSENT}": "${GDPR_CONSENT_XXX}",  # TCF consent string
    "{US_PRIVACY}": "${US_PRIVACY}",  # CCPA string
    "{GPP_STRING}": "${GPP_STRING}",  # GPP consent string
    "{GPP_SID}": "${GPP_SID}",  # GPP Section IDs
    "{LIMIT_AD_TRACKING}": "%%ADVERTISING_IDENTIFIER_IS_LAT%%",
    # ==========================================================================
    # Device & Environment Macros
    # ==========================================================================
    "{DEVICE_TYPE}": None,  # No GAM equivalent
    "{OS}": None,
    "{OS_VERSION}": None,
    "{DEVICE_MAKE}": None,
    "{DEVICE_MODEL}": None,
    "{USER_AGENT}": None,
    "{APP_BUNDLE}": None,
    "{APP_NAME}": None,
    # ==========================================================================
    # Geographic Macros
    # ==========================================================================
    "{COUNTRY}": None,
    "{REGION}": None,
    "{CITY}": None,
    "{ZIP}": None,
    "{DMA}": None,
    "{LAT}": None,
    "{LONG}": None,
    # ==========================================================================
    # Identity Macros
    # ==========================================================================
    "{DEVICE_ID}": "%%ADVERTISING_IDENTIFIER_PLAIN%%",
    "{DEVICE_ID_TYPE}": "%%ADVERTISING_IDENTIFIER_TYPE%%",
    # ==========================================================================
    # Web Context Macros
    # ==========================================================================
    "{DOMAIN}": "%%SITE%%",  # Domain of the URL parameter in ad tag
    "{PAGE_URL}": None,  # Use %%DESCRIPTION_URL%% for video context only
    "{REFERRER}": "%%REFERRER_URL_ESC%%",
    "{KEYWORDS}": None,
    # ==========================================================================
    # Placement & Position Macros
    # ==========================================================================
    "{PLACEMENT_ID}": "%epid!",  # Ad Unit ID
    "{FOLD_POSITION}": None,
    "{AD_WIDTH}": "%%WIDTH%%",
    "{AD_HEIGHT}": "%%HEIGHT%%",
    # ==========================================================================
    # Video Content Macros
    # ==========================================================================
    "{VIDEO_ID}": "%%VIDEO_ID%%",
    "{VIDEO_TITLE}": "%%VIDEO_TITLE%%",
    "{VIDEO_DURATION}": "%%VIDEO_DURATION%%",  # In milliseconds
    "{VIDEO_CATEGORY}": None,
    "{CONTENT_GENRE}": None,
    "{CONTENT_RATING}": None,
    "{PLAYER_WIDTH}": None,
    "{PLAYER_HEIGHT}": None,
    # ==========================================================================
    # Video Ad Pod Macros
    # ==========================================================================
    "{POD_POSITION}": "%%TAG_PARAM:ppos%%",
    "{POD_SIZE}": None,
    "{AD_BREAK_ID}": None,
    # ==========================================================================
    # Other Macros
    # ==========================================================================
    "{AXEM}": "%%PATTERN:axem%%",  # Filled by prebid RTD module at render time
}


def substitute_macros(url: str) -> str:
    """Substitute AdCP universal macros with GAM equivalents in a tracking URL.

    Macros without a GAM equivalent are left as-is (passthrough).

    Args:
        url: Tracking URL potentially containing AdCP macros like {CACHEBUSTER}

    Returns:
        URL with AdCP macros replaced by GAM macros where mappings exist

    Example:
        >>> substitute_macros("https://t.com/pixel?cb={CACHEBUSTER}&pid={PLACEMENT_ID}")
        'https://t.com/pixel?cb=%%CACHEBUSTER%%&pid=%epid!'
    """
    result = url
    unmapped_found: list[str] = []

    for adcp_macro, gam_macro in ADCP_TO_GAM_MACRO_MAP.items():
        if adcp_macro not in result:
            continue

        if gam_macro is not None:
            result = result.replace(adcp_macro, gam_macro)
        else:
            unmapped_found.append(adcp_macro)

    if unmapped_found:
        logger.debug(
            "Tracking URL contained unmapped AdCP macros (passed through)",
            extra={"unmapped_macros": unmapped_found},
        )

    return result


def substitute_tracking_urls(tracking_urls: list[str]) -> list[str]:
    """Apply macro substitution to a list of tracking URLs.

    Args:
        tracking_urls: List of tracking URLs

    Returns:
        List of URLs with macros substituted
    """
    return [substitute_macros(url) for url in tracking_urls]


# A declaration, native target, and advertised resolver share this SDK identity.
RESOLVER_IDENTITY_FIELDS = (
    "dialect",
    "dialect_namespace",
    "dialect_revision",
    "dialect_semantic",
    "mapping_status",
    "universal_semantic",
    "performed_by",
)


def gam_macro_capabilities() -> tuple[LibraryMacroProcessingCapability, ...]:
    """The backed declaration tuples used by BOTH discovery and trafficking.

    Google replaces its cachebuster and creative-size tokens at serving time.
    The namespace's immutable mapping revision is the SHA256 of the reviewed
    answer/2376981 snapshot; neither token spelling nor the legacy map above
    authorizes a declared operation. Only the exact none/depth-zero profiles
    below are backed here; click escaping profiles are not inferred from names.
    """
    return (
        *_macro_capability_pair("CACHEBUSTER", "CACHEBUSTER", "%%CACHEBUSTER%%"),
        *_macro_capability_pair("AD_WIDTH", "WIDTH", "%%WIDTH%%"),
    )


def _macro_capability_pair(
    universal_semantic: str, native_semantic: str, native_token: str
) -> tuple[LibraryMacroProcessingCapability, ...]:
    """One seller translation and its exact downstream GAM resolver contract."""
    target = {
        "token": native_token,
        "dialect": "vendor",
        "dialect_namespace": "https://support.google.com/admanager/answer/2376981",
        "dialect_revision": "sha256:5a1913d1459d53856aebe2f9e3339b1af74e9b86b20572a5f52651e0d196ccc2",
        "dialect_semantic": native_semantic,
        "mapping_status": "verified_universal",
        "universal_semantic": universal_semantic,
        "next_operation": "resolve_value",
        "performed_by": "source_ad_server",
        "encoding": {"kind": "none", "depth": 0},
    }
    source = LibraryMacroProcessingCapability.model_validate(
        {
            "dialect": "adcp",
            "dialect_semantic": universal_semantic,
            "mapping_status": "verified_universal",
            "universal_semantic": universal_semantic,
            "operation": "translate_to_native",
            "performed_by": "seller",
            "supported_contexts": ["url_query_value"],
            "translation_target": target,
        }
    )
    native = LibraryMacroProcessingCapability.model_validate(
        {
            **{name: target[name] for name in RESOLVER_IDENTITY_FIELDS},
            "operation": "resolve_value",
            "supported_contexts": ["url_query_value"],
            "supported_encodings": [target["encoding"]],
        }
    )
    return source, native
