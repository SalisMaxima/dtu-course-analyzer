// The publisher and both browsers accept the same data format.
const DTUDataset = (() => {
  const MAX_BYTES = 12 * 1024 * 1024;
  const gradeKeys = new Set([...DTUAnalyzer.GRADE_ORDER, "passed", "not_passed",
    "approved", "not_approved", "absent", "sick"]);
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const text = value => typeof value === "string" && value.length <= 1024;
  const percent = value => Number.isFinite(value) && value >= 0 && value <= 100;
  const count = value => Number.isSafeInteger(value) && value >= 0;
  const optional = (value, valid) => value === undefined || valid(value);

  function validVersion(version) {
    return record(version) && version.schema === 1 && typeof version.sha256 === "string"
      && /^[a-f0-9]{64}$/.test(version.sha256)
      && Number.isInteger(version.courses) && version.courses > 0 && version.courses <= 10000;
  }

  function validMetrics(row) {
    return optional(row.grade_participants, count) && optional(row.passpercent, percent)
      && optional(row.avg, value => Number.isFinite(value) && value >= -3 && value <= 12)
      && optional(row.grading_scale, scale => ["pass_fail", "mixed", "seven_point"].includes(scale))
      && optional(row.grades, grades => record(grades) && Object.entries(grades).every(([key, n]) =>
        gradeKeys.has(key) && (count(n) || (typeof n === "string" && /^\d{1,8}$/.test(n)))));
  }

  function validExam(exam) {
    // Source links are the only remote values used as navigation targets.
    return record(exam) && text(exam.histogram_course) && /^[0-9A-Z]{5}(-\d+)?$/.test(exam.histogram_course)
      && text(exam.grade_period) && /^(Summer|Winter)-\d{4}$/.test(exam.grade_period)
      && exam.grade_source === `https://karakterer.dtu.dk/Histogram/1/${exam.histogram_course}/${exam.grade_period}`
      && exam.id === exam.grade_source
      && (exam.title === null || text(exam.title)) && text(exam.identity_note)
      && ["ordinary_candidate", "resit_candidate", "undetermined"].includes(exam.classification)
      && ["exact_course_id", "manually_approved_history", "different_course_requires_review",
        "variant_requires_review"].includes(exam.identity_status)
      && ["published", "suppressed"].includes(exam.distribution_status)
      && (exam.distribution_status !== "published" || record(exam.grades))
      && optional(exam.participant_difference, Number.isSafeInteger) && validMetrics(exam);
  }

  function validate(data, courses) {
    if (!record(data) || Object.keys(data).length !== courses) throw new Error("Invalid course count");
    for (const [id, row] of Object.entries(data)) {
      if (!DTUAnalyzer.isValidCourseId(id) || !record(row) || !text(row.name_en) || !optional(row.name, text)
          || !text(row.history_collected_at) || !text(row.exam_default_note)
          || !optional(row.review_participants, count) || !validMetrics(row)
          || !["avgp", "qualityscore", "workload", "lazyscore"].every(key => optional(row[key], percent))
          || !Array.isArray(row.exam_history) || row.exam_history.length > 100
          || !row.exam_history.every(validExam)
          || !(row.default_exam_id === null || row.exam_history.some(e => e.id === row.default_exam_id))) {
        throw new Error("Invalid course or exam record");
      }
    }
  }

  async function decode(bytes, version) {
    if (bytes.byteLength > MAX_BYTES || !validVersion(version)) throw new Error("Invalid dataset metadata");
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const hash = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
    if (hash !== version.sha256) throw new Error("Dataset checksum mismatch");
    const data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    validate(data, version.courses);
    return data;
  }

  return { MAX_BYTES, validVersion, decode };
})();

if (typeof module !== "undefined") module.exports = DTUDataset;
