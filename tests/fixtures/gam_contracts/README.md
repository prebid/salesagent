# Paired GAM contracts

These are internal vendor SOAP checks, ungraded by the AdCP storyboard. One
[case sequence and expectation](../../helpers/gam_contract.py) runs against the
stand-in and the configured network. The SDK's installed default selects the API;
[vendored WSDL provenance](../gam_wsdl/README.md) supplies its offline schema.
No separate application version constant is introduced.

The live pytest leg is `tests/e2e/test_gam_contract.py` (`requires_gam`). The
stand-in leg is `tests/harness/test_gam_contract_cases.py`. Both call
`execute_case`; neither authors its own expectation. The live leg runs the
existing prerequisite check before acquiring owned resources. Use Cassini for
execution; targeting this module proves vendor SOAP calls, not an AdCP transport.

## Inventory coverage

The identifiers refer to the accepted vendor-contract inventory. They identify
finite checks, not a claim to implement every behavior exposed by a WSDL.

| Family | Executable case or guard |
| --- | --- |
| H01 | Existing `test_gam_wsdl.py` service/version guards and the unregistered-answer guard |
| H02 | `identity-fields`, `snapshot-create` |
| H03 | `snapshot-create`, nested request/reply isolation guard |
| H04 | Typed fault and invalid factory-fault guards in `test_gam_contract.py` |
| G01 | `snapshot-create`, `creative-kinds-batch`, `priority-storage`, `calculated-booking-fields`, `booked-display-line-defaults`, `booked-standard-lines`, `booking-clock-and-flight` |
| G02 | `query-pages` |
| G03 | `placeholder-readback`, `native-template-placeholder` |
| G04 | `line-update-atomicity`, `priority-storage` |
| G05 | `order-actions`, `pause-resume`, `booked-standard-lines`, `booking-clock-and-flight` |
| G06 | `identity-fields`, `network-discovery` |
| G07 | `custom-targeting` |
| G08 | `creative-updates` |
| G09 | `association-keys-actions`, `unassociated-creative-actions` |
| G10 | `association-keys-actions`, `unassociated-creative-actions` |
| G11 | `report-lifecycle` |
| S01 | `reserved-urls` |
| S02 | `none-goal` |
| S03 | `association-sizes` |
| S04 | `clickthrough` |
| S05 | `pause-resume` |
| S06 | `pause-resume` |
| U01 | Existing unknown-service/operation and unregistered-answer guards |

## Evidence and limits

`network-discovery` checks that the current network occurs exactly once among
networks accessible to the configured login. Its no-argument request passes the
same selected-WSDL boundary as the current-network read; the existing admin
OAuth fixture remains independently configurable through `all_networks`.
The [selected NetworkService reference](https://developers.google.com/ad-manager/api/reference/v202608/NetworkService#getAllNetworks)
defines the accessible-network list. Authentication and network-header setup are
unchanged; successful live discovery must be observed rather than inferred from
the fixture.

Each live artifact records the actual installed distribution and SDK namespace,
the original request at the SDK packing/send seam, packed request, replies and
allowlisted typed fault fields. IDs are recorded by entity kind and natural name;
association identity is the line-item/creative pair. Batches are matched by name,
not by zipping response order onto requests. There is no global ID rewrite or
array sort. Only the two named size cases compare size multiplicities/sets; raw
orders remain in their artifacts. Actual consecutive placeholder reads can
reorder the same unchanged sizes.

Each natural key retains a list of IDs, so a successful duplicate-name create
cannot overwrite the earlier identity. The paired backend explicitly selects a
finite observed network profile for PRICE_PRIORITY refusals at 11 and 14; the
generic fixture leaves that profile disabled. This models the configured
network's observed validity, not a global range or permission policy.

The display-line defaults fixture records fields returned by both the line
create and the post-approval read in live run `ab3c47b5`. The real network's
empty `webPropertyCode` is checked separately. Zeep represents that present
empty string as `None` on read, and the SOAP parity comparison retains its
element. The stand-in authors its defaults independently of this fixture.

The paired backend also opts into the singleton-order duplicate profile observed
in selected-version run `b9a59d93`: the same name and advertiser raises the generated
`UniqueError` with `errorString=UniqueError.NOT_UNIQUE`, `[0].name` and the authored
name as trigger. This type has no reason field or enum. Its dedicated factory
renders only those observed fields through the WSDL; enum-bearing faults still
validate their declared reason. Generic fixtures leave this profile off, and
the different-advertiser control is a fixture scope check, not a vendor guarantee.
Multi-order creates are outside this configured duplicate profile.

The three C3 observer extensions cover line-item CREATE batches, order-name and
advertiser reconciliation, and archive with an unarchived DRAFT child. Their new
vendor laws remain ungraded where GAM quota prevents observation. Mixed CREATE
censuses check ownership and per-key query consistency without asserting an
unobserved zero-row/atomicity law. Response withholding and archive-fault
controls are explicitly injected. They do not prove the application's executor
replay, concurrency or compensation behavior, or serving-active child archival.

The six seed rules originate in historical issue #2621; issue #2636 specifically
supplies the older pause/resume probes. New observations must name their actual
runtime and source. An old observation does not become a new-version fact merely
by changing its citation. The reserved-URL case checks five refusals and three
accepted URLs. In run `b5a0c309`, GAM accepted both the prebid.org subdomain
and independent .com hostname even though neither resolved on the fleet.

`priority-storage` isolates default, explicit create and update candidates. A
network's documented-range refusal is retained under the subtype/reason actually
returned; it is not relabeled as a permission fault. A refused candidate does not
prove successful nondefault storage. See the selected
[priority reference](https://developers.google.com/ad-manager/api/reference/v202608/LineItemService.LineItem#priority).

G07 owns a short UUID key name and full run-prefixed display name. Its cleanup
rereads ownership, deletes that key's values before deleting the key, and checks
both results. Google's
[delete-key contract](https://developers.google.com/ad-manager/api/reference/v202608/CustomTargetingService.DeleteCustomTargetingKeys)
explicitly leaves values behind if they are not separately deleted. Apostrophes
are prohibited in stored value names, so the bound quote probe grades a valid
no-match lookup. The previously hand-escaped producer request is preserved as a
distinct naturally rejected request, not treated as an accepted query.

Orders and line items use the existing prefix-owned archive lifecycle. Creatives
remain on the network; they have no archive operation. Partial setup still runs
cleanup, and primary and cleanup failures are both preserved. Signed report
URLs are not retained; reports compare parsed content for newly owned orders
with no previous-day delivery. Synthetic report metrics and externally injected
quota/auth/update/association faults remain explicit stand-in controls, not
natural serving evidence. The booking clock returns network-local GAM DateTime fields at whole-second precision.
The paired clock case checks the actual write intervals, the empty order flight,
and the order and line after approval. Replay tries the whole seconds inside the
native POST intervals and compares every reply and the owned census for the
same clock assignment.

The earlier live `snapshot-create` receipt mutated a defensive view, so it did
not grade native creative-reply aliasing. The strengthened shared case and its
deliberately aliased stand-in probe must be distinguished from that historical
receipt; no historical pass is relabeled as proof of the new assertion.

Injected subtype/reason pairs are rendered and XSD-validated through the selected
service's generated SDK types. Invalid pairs fail at setup. Rule-deletion probes
invoke the actual common seed cases and require them to detect the defect.
Unsupported operations and requests without a configured answer fail explicitly.
Quota-caused failed tests remain failed and leave affected behavior unobserved;
no quota exception fabricates a successful contract observation.

Configured GAM BDD scenarios enroll when their network is constructed. The
application and the pytest worker each seal their own SDK traffic, including
fixture bookings and seller approval. A complete matching scenario writes
`gam-parity/<scenario-hash>/result.json` beside the suite report. Its operations
and independent before/after ownership reads remain available for diagnosis.

The fixture's immediate line start resolves at the second whole minute after
the write minute. Location metadata in `line-location-metadata.json` records
the served GEO rows from the configured targeting scenarios. GAM may permute
unique dimensions in the line placeholders and the association serving sizes.
Replay pairs each dimension and grades every field of that member. Duplicate
dimensions keep their recorded order.

For image and tag creatives the serving preview uses the creative's size. An
HTML5 upload uses its served asset's size. The paired HTML5 case covers the
factory's specific 201-byte bundle and its 2,922-byte processed asset. The SDK
returns its file name, size, issued asset ID and asset URL and omits the upload
bytes. Repeated reads must refer to the same asset. The preview URL's issued
`gct` can rotate; its scheme, host, path, network, size and other query
components are compared.

A configured scenario whose initial GAM connection, directory lookup, or first
owned census fails records a `setup` receipt. The original pytest error is
retained, with zero observed buyer operations. A `replay` receipt records
the operations observed after setup and the outcome of grading them.

A new draft line sets its parent's flight and modification time. Its create
reply omits delivery stats. Its first read supplies zero delivery counts.
The paired daily impressions case covers a CPM booking over 12 calendar dates.
Associating a creative with an approved future line makes that line ready and
updates the line and order timestamps. The creative keeps its own timestamp.
For the 300×250 HTML5 creative backed by the 1×1 served asset, the create
reply has `overrideSize=false` and the subsequent creative read has `true`.

The served HTML5 URL names the network's numeric directory ID and the
creative's advertiser, followed by an issued upload path. Replay resolves
both owners independently and checks that later reads keep the issued URL.

An unassociated creative returns a complete empty association page. Its two
counts are zero, with no repeated result elements. Activating and deactivating
its associations each reports zero changes. Replay retains both counts and
grades the empty page as well as pages with rows.
