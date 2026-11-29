# Command centre and district view

Goal: KPIs and alerts for the MS; capacity map, mock 108 and surge alerts for the CMHO.

Users: MS: `/command`; CMHO: `/district`.

Inputs: Live hospital state; synthetic district facilities.

Outputs: KPI cards, alerts with links, charts; facility list; 108 recommendation with ETA.

Must:
- 108 recommends the nearest facility *with* the needed capacity and says which nearer one was skipped.
- District facilities are labelled synthetic.

Approval: — (read only; 108 requests are audited)

Acceptance tests:
- [test] backend/tests/test_operations.py::test_command_overview_and_district — KPIs, map data, 108 routing
