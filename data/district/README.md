# Indore district facility register (draft)

`indore_facilities_draft.csv` lists public facilities in Indore district that public sources confirm exist
(see the `source` column). It is a **draft for the CMHO office to verify**, not an official register:

- **Locations are approximate** (town centre or campus). Correct `lat`/`lon` before relying on travel times.
- **Bed, ICU and emergency totals are left blank** because sources disagree or do not say. Each facility enters its
  own totals in its first report through its update link.
- The official list (MP Health, *List of Community Health Centres*) could not be read when this was drafted (the
  site's TLS certificate failed); compare against it, and add the HFR ID from ABDM's Health Facility Registry.
- Missing on purpose: the District Hospital and other CHCs (for example Hatod), because no reliable source was found.

Nothing here reaches 108: a facility is recommended only after it has reported fresh capacity itself.
Import: District → Facilities → choose this CSV (extra columns are ignored).
