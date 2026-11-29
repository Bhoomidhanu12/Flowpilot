/** Which modules each role sees on the home screen (the API enforces the same roles). */
export interface Module { href: string; title: string; text: string; roles: string[] }

const ALL = ["doctor", "nurse", "bed_manager", "medical_superintendent", "cmho", "admin"];

export const MODULES: Module[] = [
  { href: "/command", title: "Command centre", text: "KPIs, alerts, charts and the planning copilot.", roles: ["medical_superintendent", "bed_manager", "admin"] },
  { href: "/beds", title: "Bed board", text: "Live beds by ward, cleaning, and the 2/4/8-hour forecast.", roles: ["nurse", "bed_manager", "medical_superintendent", "admin", "doctor"] },
  { href: "/doctor", title: "AI scribe", text: "Consent, record, review the draft note, sign.", roles: ["doctor"] },
  { href: "/nurse", title: "Shift handover", text: "SBAR handover with red flags; acknowledged by the next shift.", roles: ["nurse", "admin"] },
  { href: "/discharge", title: "Discharge", text: "Order once; pharmacy, billing and transport run in parallel.", roles: ["doctor", "nurse", "bed_manager", "medical_superintendent", "admin"] },
  { href: "/front-desk", title: "OPD front desk", text: "Queues by department, department changes, call next, TV display.", roles: ["nurse", "bed_manager", "medical_superintendent", "admin"] },
  { href: "/staffing", title: "Staffing", text: "Roster, absences and replacement suggestions.", roles: ["medical_superintendent", "admin", "nurse", "bed_manager", "doctor"] },
  { href: "/reports", title: "Reports", text: "Daily census, surveillance draft, quality indicators, PDF/Excel.", roles: ["medical_superintendent", "admin", "cmho", "bed_manager"] },
  { href: "/district", title: "District", text: "Indore district capacity, 108 routing, disease surge alerts.", roles: ["cmho", "medical_superintendent", "admin"] },
  { href: "/impact", title: "Impact", text: "Waiting times and flow: before and after FlowPilot.", roles: ALL },
  { href: "/harness", title: "AI safety", text: "Evaluation results, who approves what, and AI activity logs.", roles: ALL },
  { href: "/admin", title: "Administration", text: "Staff accounts, password resets, hospital name.", roles: ["admin"] },
];

export const PATIENT_LINK = { href: "/opd", title: "Patient registration", text: "Share this link or show it on a QR code: patients register in Hindi or English and get a token." };
