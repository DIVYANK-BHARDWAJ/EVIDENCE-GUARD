# KSP Product Scope

## Hackathon demo flow

1. Import synthetic incident, person, location, and police-station records.
2. Show state-to-district-to-station crime trends on an interactive map.
3. Open a hotspot to inspect its time window and contributing incidents.
4. Traverse an incident-person-location graph to expose a hidden association.
5. Open a repeat-offender profile and compare modus-operandi similarities.
6. Search linked CCTV evidence with natural language and play the exact segment.
7. Review an explainable anomaly alert with its baseline and supporting records.

## Milestones

### M1: Integrated records

- Define normalized incident, person, victim, location, station, and MO schemas.
- Add CSV/XLSX ingestion with validation, deduplication, and provenance.
- Use synthetic, anonymized data for development and demonstrations.

### M2: Spatial and temporal intelligence

- Add district and police-station drill-down maps.
- Compute transparent hotspot and historical-baseline metrics.
- Add configurable category-spike alerts.

### M3: Link and behavioral analysis

- Model typed relationships between people, incidents, locations, and evidence.
- Surface repeat entities and cross-jurisdiction associations.
- Add explainable MO-similarity scoring.

### M4: Evidence fusion

- Link videos and timestamped search results to incidents.
- Preserve evidence provenance and access history.
- Export an analyst-reviewed intelligence report.

## Explicit non-goals for the hackathon

- Automated enforcement decisions.
- Face recognition or identity inference from biometric data.
- Individual criminality or recidivism scores.
- Production deployment using real citizen records.
