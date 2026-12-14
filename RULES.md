# Medicare rules this system enforces (K0001, Illinois)

Every rule has an ID. The validator and the case engine cite these IDs, so each
check traces back to a source. Illinois is in DME MAC **Jurisdiction B (CGS)**.

Status key: **verified** = read in the source document. **secondary** = only from
search summaries or non-Medicare payers; not enforced in code.

## Sources

- [S1] CGS, *Documentation Checklist: Manual Wheelchair Bases*, Jurisdictions B & C, revised Oct 2, 2026. https://www.cgsmedicare.com/jb/checklists/mwc.pdf
- [S2] DME MAC Medical Directors, *Dear Physician letter: Manual Wheelchair Bases*, revised Oct 2026 (summary of LCD L33788 and article A52497). https://www.cgsmedicare.com/jc/dpl/dpl_manual_wheelchairs.pdf
- [S3] *DME MAC Jurisdiction B Supplier Manual*, Ch. 3 Supplier Documentation, Fall 2026. https://www.cgsmedicare.com/jb/pubs/pdf/chpt3.pdf
- [S4] CGS, *Prior Authorization: Manual Wheelchairs* (JB). https://www.cgsmedicare.com/jb/pa/manual-wheelchairs.html
- [S5] CMS, *Required Face-to-Face Encounter and Written Order Prior to Delivery List*, effective 08/12/2024 (mirror copy; cms.gov blocks automated fetches).
- [S6] CMS, *2026 Medicare Parts A & B Premiums and Deductibles*. https://www.cms.gov/newsroom/fact-sheets/2026-medicare-parts-b-premiums-deductibles
- [S7] Medicare.gov DME coverage pages (search summaries only; medicare.gov returns 403 to automated fetches). https://www.medicare.gov/coverage/durable-medical-equipment-dme-coverage

Not read directly: LCD L33788, article A52497 and article A55426 on cms.gov (403). S1–S3 summarize them.

## R1: The written order (standard written order, SWO), verified [S3 p.3, S1 p.1]

"An SWO must be communicated to the supplier prior to claim submission." It must contain:

| ID | Element | Validator check |
|---|---|---|
| R1.1 | Beneficiary's name **or** MBI | matches the case patient |
| R1.2 | Order date | present; not in the future; on or after the PCP visit |
| R1.3 | General description of the item: a general description, a HCPCS code, a HCPCS narrative, or brand/model | must describe a standard manual wheelchair / K0001, not another base (K0002–K0009, E1161, transport chair) |
| R1.4 | Quantity, if applicable | 1 |
| R1.5 | Treating practitioner's name **or** NPI | matches the case PCP |
| R1.6 | Treating practitioner's signature | present; stamped signatures not acceptable [S3 p.4] |

- R1.7: The **verbal order** in Eleanor's chart is not enough to bill. An SWO has to reach the supplier before the claim is submitted [S3 p.1, p.3]. This is why the case starts by chasing the written order.
- R1.8: An item with no order at all is billed with the **EY** modifier [S1 p.4]. The system never lets that happen; it blocks the hand-off instead.

## R2: Coverage criteria for K0001, verified [S2 p.1–2]

"An MWC, described by HCPCS code K0001, for use inside the home is covered if the following general coverage criteria **A–E and either G or F** are met":

- **A** A mobility limitation significantly impairs one or more mobility-related activities of daily living (toileting, feeding, dressing, grooming, bathing) in the home.
- **B** It cannot be sufficiently resolved with an appropriately fitted cane or walker.
- **C** The home provides adequate access between rooms, maneuvering space and surfaces for the wheelchair.
- **D** The wheelchair will significantly improve those activities and will be used regularly in the home.
- **E** The patient has not said they are unwilling to use it.
- **F** The patient can safely self-propel it, **or**
- **G** a caregiver is available, willing and able to help.

**Design decision:** criteria A, B and D–G are clinical judgments recorded in the PCP's chart. The system **never decides them, and no LLM judges them**. It asks the PCP's office to confirm the chart documents them, and records that confirmation as a fact with its source. Criterion C comes from the supplier's home assessment (R5).

## R3: Claim modifiers, verified [S1 p.4]

- R3.1: Add **KX** to the wheelchair base "only if all of the coverage criteria … have been met."
- R3.2: If the criteria aren't all met: **GA** (a valid Advance Beneficiary Notice is on file) or **GZ** (none on file).
- R3.3: **GY** if the chair is only for use outside the home. That's non-covered, because the DME benefit requires use in the home [S2 p.1].
- R3.4: "Claim lines billed without a KX, GA, GY, or GZ modifier will be rejected as missing information."

The validator derives the expected modifier from facts: KX only when the R2 confirmation and the R5 home assessment are both recorded. Otherwise it blocks the hand-off; it doesn't bill GA/GZ on the patient's behalf. The claim check accepts only KX: a supplier's claim billed GA, GZ or GY stops the case for a person (a covered item billed as not covered can leave the patient paying in full).

## R4: Prior authorization and face-to-face rules

- R4.1 **Prior authorization: not required for K0001.** Verified [S4]: "CMS requires prior authorization for the following manual wheelchair for all states and territories: K0005 (Effective October 28, 2026 Nationwide)." No other manual wheelchair base is listed.
- R4.2 **Face-to-face visit and written order before delivery: K0001 is not on the list.** Verified against the 08/12/2024 list [S5], whose only wheelchair codes are power mobility devices (K0800–K0864). The newer list (reportedly effective 04/13/2026) was **not verified**.
- **Design decision:** the system **requires the signed SWO before delivery anyway**. It costs a few days at most, it removes the open question about the 2026 list, and it means the supplier is never exposed to an unbillable delivery. In this case the PCP visit already happened 3 days ago, so a face-to-face requirement would be met in any event.

## R5: What the supplier must do and keep, verified [S1 p.1]

- R5.1 **Home assessment** (in person or from information the patient gives) covering access between rooms, maneuvering space, surfaces and obstacles. This satisfies coverage criterion C.
- R5.2 **Proof of delivery:** beneficiary name, delivery address, quantity, item description, beneficiary (or designee) signature, delivery date.
- R5.3 Records kept for 7 years from the date of service [S3 p.1].

## R6: What Eleanor pays

- R6.1 Verified [S6]: the 2026 Part B deductible is **$283**.
- R6.2 From Medicare.gov, search summaries only [S7]: after the deductible she pays **20% of the Medicare-approved amount**, *if the supplier accepts assignment*. A supplier that doesn't accept assignment has no limit on what it can charge. For rentals, the supplier should accept assignment **for all rental months**.
- **Design consequences:**
  - "Do you accept Medicare assignment for all rental months?" becomes a **required question on every supplier call**. A "no" disqualifies the supplier. The brief's three questions don't include it; the cost rule adds it.
  - Eleanor has no supplemental (Medigap) plan, so the deductible and the 20% are all hers.
  - The **Medicare-approved amount for K0001 in Illinois is not in our data** (the fee schedule wasn't read), so it is a **mock value, labelled as such**. The cost formula is real; the dollar input is not.

## R7: Rental, secondary (not enforced)

Non-Medicare payer documents say K0001 is a **capped rental** item: rented monthly for up to 13 months, then owned by the patient, billed with RR and KH/KI/KJ. Sources disagree on the details, so the validator doesn't check rental modifiers. Patient messages say "rented monthly; you pay 20% of each month's approved amount" and stop there.

## Rules the system adds on top (operations, not Medicare)

These are business rules for working the case, not Medicare rules. Their values are configurable, and each is a decision the system makes explicit:

- The supplier must answer yes to: Medicare-enrolled (given by the directory), taking new Medicare patients, K0001 in stock or available within the delivery window, serves 60625, and accepts assignment for all months.
- A commitment ("I'll deliver Thursday", "we'll sign it today") gets a deadline. If it passes without proof, follow up; after N missed deadlines, move on or escalate.
- The system never improvises what Eleanor will pay: code writes the cost sentence; the AI may only say it. Every dollar amount, percent, phone number and date the caller says is checked against the fact sheet.

### When the case goes to a person (each escalation cites one of these)

Rules marked (task) queue a task for a person and the case keeps going: a patient's question
shouldn't stop supplier and doctor work overnight. Every other rule stops the case. The case is
never marked done while a task is open. (A business decision, not a Medicare rule.)

| Rule | Trigger |
|---|---|
| R2 | The doctor's office says the coverage criteria are not documented |
| OPS.pcp_unresponsive | The doctor's office missed its promise after the allowed nudges |
| OPS.pcp_unreachable | The doctor's office did not pick up 3 calls in a row (3 hours apart) |
| OPS.order_uncorrectable | The written order still fails R1 after the allowed correction requests |
| OPS.suppliers_exhausted | No supplier in the directory qualifies |
| OPS.missed_promise | The chosen supplier missed a promise after the allowed follow-up |
| OPS.claim_check | The supplier's claim doesn't match the order or rules (code, modifier) |
| OPS.patient_unreachable | Eleanor was not reached after the allowed tries |
| OPS.patient_requested_human | Eleanor asked for a person, or agreed to have a question passed to the care team (task) |
| OPS.patient_confused_about_cost | Eleanor still didn't understand what she'll pay (task) |
| OPS.delivery_disputed | The supplier reports delivery, but Eleanor says it hasn't arrived |
| OPS.unverified_statement | The AI caller said a number or date that isn't on the fact sheet (task) |
| OPS.human_tasks_open | Everything is done, but a queued task hasn't been closed by a person |
| OPS.stuck / OPS.loop_guard | Nothing left to do but the case isn't done, or too many steps (safety nets) |
