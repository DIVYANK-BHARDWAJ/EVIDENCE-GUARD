# Person Search Parameters and Appearance-Change Strategy

## Purpose

This document defines searchable observations for locating a person across CCTV or bodycam footage. It is designed for **candidate retrieval and human review**, not facial recognition or automated identity decisions. A search result must always show the source clip, camera, timestamp, confidence, and the observations that produced the match.

EvidenceGuard currently indexes CLIP frame embeddings, YOLO object labels, timestamps, camera IDs, and transcripts. It can already retrieve a query such as `person in red shirt camera:gate-north object:person`. The parameters below describe the next metadata layer needed for more reliable person searches.

## Important constraint

The product guardrails prohibit facial recognition and identity inference. Do not turn face shape, nose shape, eye shape, skin tone, or other biometric traits into a person-identification score. If faces appear in a clip, they may be used only for a human reviewer to inspect the original evidence under the applicable policy; they are not indexed as an identity template.

## Searchable parameter groups

| Group | Parameters to record or search | Change resistance | Notes |
|---|---|---|---|
| Scene and time | camera ID, date/time, direction of travel, entry/exit point, nearby landmark, companion count | High | Start every search with known location and time constraints. |
| Body presentation | approximate height band, build band, adult/child estimate, gait/limp observed by reviewer, posture | Medium | Record coarse ranges and observations, never exact biometric measurements or identity claims. |
| Head appearance | hat/cap/helmet, hood, head covering, hair visible/not visible, hair colour/length, glasses/goggles/mask | Low to medium | Hats, masks, goggles, and hairstyle can be removed or changed; treat them as optional clues. |
| Upper body | coat/jacket/shirt type, primary/secondary colour, sleeve length, logo/text/pattern, backpack strap | Low | Clothing colours should be normalized (for example, red, blue, black) and recorded with confidence. |
| Lower body | trousers/skirt/shorts type, primary colour, pattern, footwear type/colour | Low to medium | Footwear and unusual patterns can help, but are still appearance clues. |
| Carried or worn items | bag type/colour, umbrella, phone, parcel, helmet, jewellery only when clearly visible | Medium | Distinctive objects can persist after a clothing change. Avoid sensitive inferences from religious or medical items. |
| Behaviour and context | object picked up/carried, door used, queue position, vehicle entered, interaction time, route segment | High | Prefer observable actions and paths over appearance alone. |
| Cross-camera evidence | source camera, destination camera, estimated transit window, route topology, same object/action sequence | High | Use as corroboration after viewing the relevant clips. |

## Why a changed hat should not end the search

Appearance is not identity. A suspect may change or discard a cap, jacket, mask, glasses, or bag. Therefore the system should treat clothing and headwear as **soft, time-bound attributes**, not required identity conditions.

For a query such as “person in a black cap”, use the cap to find the first candidate clip. From that reviewed clip, an investigator should create an evidence-backed search profile with multiple independent clues:

```text
Observed at gate-north, 14:05–14:08
black cap (may change)
blue backpack (may persist)
dark trousers and white shoes (may change)
left through east exit
carried a rectangular parcel
```

The follow-up search should emphasise route, time, carried item, body-presentation range, and observed actions. It should not require the black cap. Results are candidates for review, not a statement that all clips show the same individual.

## Recommended data model

Add a person-observation record associated with a specific video interval, rather than adding identity fields to `users`, `videos`, or `detected_objects`.

| Field | Example | Reason |
|---|---|---|
| `observation_id` | UUID | Stable record identifier. |
| `video_id`, `start_time`, `end_time`, `camera_id` | `...`, `843.2`, `851.5`, `gate-north` | Makes every observation traceable to footage. |
| `attribute_type` | `headwear`, `upper_clothing_colour`, `carried_item`, `route_action` | Supports structured filtering. |
| `value` | `cap`, `blue`, `backpack`, `left via east exit` | Normalized observation value. |
| `confidence` | `0.78` | Model/reviewer confidence; not identity confidence. |
| `source` | `model`, `reviewer`, `imported` | Separates generated and human-entered metadata. |
| `valid_from`, `valid_to` | timestamps | Allows an attribute to expire after a clothing change. |
| `review_status` | `unreviewed`, `confirmed_observation`, `rejected` | Ensures human verification is visible. |
| `created_by`, `created_at` | operator and time | Supports auditability. |

Store optional bounding boxes or cropped-person thumbnails only if retention, access, and privacy controls are approved. They should link back to their source frame and never become face embeddings.

## Matching approach

1. **Retrieve broad candidates.** Use semantic search plus `object:person`, camera, and time filters.
2. **Apply hard evidence filters.** Keep only known scene/time bounds and explicit event constraints, such as a camera exit or a carried parcel visible in the source clip.
3. **Score soft attributes separately.** Colours, clothing, hat, goggles, and bag should add explanation-rich relevance signals; any changed or missing soft attribute must not automatically reject a candidate.
4. **Use route continuity.** Rank candidates from connected cameras within plausible transit windows, while clearly showing the transition assumptions.
5. **Require review.** Present a side-by-side clip comparison and allow the investigator to mark each observation confirmed, uncertain, or rejected.

An explainable result might read: “Candidate ranked for east-exit route, blue backpack, and rectangular parcel; cap does not match and was not required.” This is preferable to an opaque “same person” label.

## Query and UI suggestions

Use attribute filters as optional clauses, for example:

```text
person camera:gate-north after:14:05 before:14:10
attribute:carried_item=rectangular-parcel
attribute:bag=backpack
route:east-exit
```

The UI should offer:

- a structured observation form with a confidence and “may have changed” toggle;
- separate **required evidence** and **helpful appearance clues** sections;
- a timeline that shows when an attribute was first and last observed;
- side-by-side source clips, not a single identity verdict;
- a visible warning when results depend primarily on clothing or a low-confidence model attribute.

## Delivery order

1. Add reviewed observation records and an audit event for creating, changing, or rejecting them.
2. Add structured filters for clothing, headwear, bags, and observed actions; keep all appearance filters optional by default.
3. Add camera topology and transit-window support to strengthen cross-camera review.
4. Evaluate precision and recall against consented, representative footage, including deliberate clothing and accessory changes.
5. Add retention, camera-scoped access, and privacy review before storing crops or any sensitive observation metadata.

## Acceptance criteria

- A reviewer can search for a person without specifying their original hat or clothing.
- Every result links to an underlying clip and lists the matching and conflicting observations.
- No result is labelled as a confirmed identity by the model.
- Changed clothing/headwear lowers relevance only when appropriate; it does not erase route, time, object, or action evidence.
- Creation and review of observations are auditable and restricted to authorized roles.
