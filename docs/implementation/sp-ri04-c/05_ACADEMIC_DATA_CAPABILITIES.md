# 05 — Academic Data Capabilities

`GET /api/spark/academic/<section>/` — scope `academic:read`, executed as
the verified delegated user. Seven sections; unknown section → 404.

| Section | Returns | Source |
|---|---|---|
| `profile` | user_id, username, programme, department/faculty/school, academic level, current semester + year, enrolled units | `StudentAcademicEnrollmentService.get_student_academic_summary` |
| `units` | enrolled unit list + count | same |
| `semester` | current semester, academic year, academic level | same |
| `documents` | enrolled-unit → authorized document associations (title, category, unit, `is_primary`) | `DocumentAccessPolicy.authorized_documents` ∩ `DocumentAcademicUnit`; unauthorized docs never appear (no existence oracle) |
| `textbooks` | prescribed-textbook candidates **with explicit uncertainty** | authorized docs `category__code='book'` |
| `timetable` | active programme timetable (title, revision, schedule_data) or `{active:false}` | `ProgrammeTimetableManager.get_active_timetable` |
| `planner` | study plans + upcoming scheduled blocks | `SparkStudyPlan`, `SparkStudyBlock` (existing Spark-in-Vasto models) |

## Design rules honored

- **No invented records**: every field maps to an existing model/service.
  Empty states are explicit (`{active:false}`, `[]`), never fabricated.
- **No writes**: all sections are GET-only projections.
- **Authorization is the user's own**: the delegated user sees exactly
  what their interactive account can see; the bridge adds no privilege.
- **Textbook honesty**: Vasto has no authoritative prescribed-textbook
  field. `textbooks` returns `prescribed_textbook_designation: "none"`
  plus an `uncertainty` string and candidates inferred only from
  category + unit association. Spark must not treat candidates as
  prescribed.
- **Sanitized errors**: section failures → 500 `{error:{code:'internal'}}`
  with `logger.exception` server-side only; success logs carry
  `section`, `jti`, `uid` — no content, no tokens.

## Verified live

All seven sections returned real data for `sp_ri04c_student`
(enrolled SMA B203 + SCS B207): profile/units/semester populated,
documents returned 39 unit-associated authorized docs, textbooks
timetable/planner returned honest empty states (doc 13).
