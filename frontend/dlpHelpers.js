const VALID_STATUSES = new Set(['PASS', 'FAIL', 'INCONCLUSIVE'])

const PRIORITY_CHECK_CODES = ['VER-01', 'VER-02', 'VER-03', 'VER-04', 'VER-06']

const CHECK_LABELS = {
  'VER-01': 'Kiểm tra luồng văn bản & vector PDF',
  'VER-02': 'Kiểm tra hình ảnh & Re-OCR 300 DPI',
  'VER-03': 'Kiểm tra Metadata, XMP & Annotations',
  'VER-04': 'Kiểm tra toàn vẹn hình học & số trang',
  'VER-06': 'Quét ML ngoài vùng che còn sót',
  'VER-SUBPROCESS': 'Kiểm tra tiến trình cô lập (sandbox)',
}

const PAGE_WARNING_MESSAGES = {
  PDF_BOMB_DETECTED:
    'PDF bị từ chối vì không đáp ứng giới hạn an toàn. Hãy giảm dung lượng ảnh hoặc chia nhỏ PDF rồi tải lại.',
  PDF_UNSUPPORTED_FILTER:
    'PDF dùng kiểu mã hóa dữ liệu chưa được hỗ trợ. Hãy xuất lại PDF bằng công cụ khác rồi tải lên.',
  UNTRUSTED_INVISIBLE_OCR_LAYER:
    'Phát hiện lớp chữ OCR ẩn không đáng tin — hệ thống đã bỏ qua và cần kiểm tra trực quan kỹ.',
  VECTOR_ONLY_NO_SELECTABLE_TEXT:
    'Trang chỉ chứa nét vẽ vector, không có văn bản chọn được — cần kiểm tra trực quan kỹ.',
  EMPTY_PAGE_NO_TEXT_OR_IMAGE:
    'Trang trống hoặc không trích xuất được văn bản lẫn hình ảnh.',
  EMPTY_NATIVE_TEXT:
    'Trang PDF native không có lớp văn bản trích xuất được.',
  NATIVE_EXTRACTION_FAILED:
    'Không trích xuất được dữ liệu từ trang PDF native — cần kiểm tra lại.',
  SCANNED_EXTRACTION_FAILED:
    'Không xử lý được trang PDF quét (scan) — vui lòng thử phân tích lại trang.',
  OCR_ENGINE_ERROR:
    'Bộ máy OCR gặp lỗi khi đọc trang này — vui lòng thử phân tích lại trang.',
  OCR_TIMEOUT:
    'Quá thời gian xử lý OCR cho trang này — vui lòng thử phân tích lại trang.',
  OCR_EXTRACTION_FAILED:
    'Trích xuất OCR trang thất bại — vui lòng thử phân tích lại trang.',
  OCR_ENGINE_UNAVAILABLE:
    'Dịch vụ OCR tạm thời không khả dụng — vui lòng thử lại sau.',
  LOW_OCR_CONFIDENCE:
    'Độ tin cậy OCR thấp — cần rà soát kỹ các vùng PII trên trang.',
  EMPTY_IMAGE_PAGE:
    'Trang hình ảnh không chứa nội dung chữ nhận diện được.',
  ML_DEGRADED_RULE_ONLY:
    'Mô hình ML suy giảm sang chế độ chỉ dùng luật — vui lòng rà soát kỹ trang này.',
  GARBLED_TEXT:
    'Phát hiện chuỗi ký tự nhiễu hoặc sai bảng mã — cần kiểm tra trực quan kỹ.',
  HANDWRITING_SUSPECTED:
    'Nghi ngờ có chữ viết tay hoặc chữ ký — cần tự khoanh bổ sung nếu còn sót PII.',
  VERIFICATION_FAILED:
    'Kiểm định DLP thất bại (FAIL) — tài liệu chưa đạt điều kiện tải xuống.',
  VERIFICATION_INCONCLUSIVE:
    'Kiểm định DLP chưa thể kết luận (INCONCLUSIVE) — tải xuống bị khóa an toàn.',
  EXPORT_SUPERSEDED:
    'Tác vụ xuất PDF đã bị thay thế bởi phiên bản khóa mới hơn.',
  PAGE_RETRY_SUPERSEDED:
    'Tác vụ phân tích lại trang đã bị thay thế bởi yêu cầu mới hơn.',
  JOB_LEASE_EXPIRED_MAX_ATTEMPTS:
    'Tác vụ nền hết hạn giữ khóa sau khi vượt số lần thử tối đa.',
  REDACTION_ENGINE_UNAVAILABLE:
    'Bộ máy che hủy PDF tạm thời chưa sẵn sàng trên hệ thống.',
}

const MAX_WARNING_LENGTH = 240
const CONTROL_CHAR_REGEX = /[\u0000-\u001f\u007f]/g
const ANSI_ESCAPE_REGEX = /\x1b\[[0-9;]*[a-zA-Z]/g

function stripControlChars(raw) {
  if (typeof raw !== 'string') return ''
  return raw
    .replace(ANSI_ESCAPE_REGEX, '')
    .replace(CONTROL_CHAR_REGEX, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

export function normalizeVerificationStatus(raw) {
  if (raw === null || raw === undefined || raw === '') return null
  const normalized = String(raw).trim().toUpperCase()
  if (!normalized) return null
  return VALID_STATUSES.has(normalized) ? normalized : 'INCONCLUSIVE'
}

function sanitizeFinding(rawFinding) {
  if (!rawFinding || typeof rawFinding !== 'object') return null
  const rawPage = rawFinding.pageNumber ?? rawFinding.page_number
  const numericPage = rawPage === null || rawPage === undefined ? null : Number(rawPage)
  const pageNumber = Number.isInteger(numericPage) && numericPage >= 1 ? numericPage : null
  const category = stripControlChars(String(rawFinding.category ?? '')).slice(0, 64)
  const detail = stripControlChars(String(rawFinding.detail ?? rawFinding.message ?? '')).slice(
    0,
    MAX_WARNING_LENGTH,
  )
  return {
    category: category || null,
    pageNumber,
    detail: detail || null,
  }
}

export function extractVerificationChecks(verification) {
  const rawChecks = verification?.details?.checks
  if (!rawChecks) return null

  const entries = Array.isArray(rawChecks)
    ? rawChecks.map((item) => [item?.check_code ?? item?.checkCode ?? item?.code, item])
    : typeof rawChecks === 'object'
      ? Object.entries(rawChecks)
      : []

  const normalized = []
  for (const [keyCode, item] of entries) {
    if (!item || typeof item !== 'object') continue
    const rawCode = item.check_code ?? item.checkCode ?? item.code ?? keyCode
    const code = stripControlChars(String(rawCode || '')).toUpperCase()
    if (!code) continue

    const rawFindings = Array.isArray(item.findings) ? item.findings : []
    const findings = rawFindings.map(sanitizeFinding).filter(Boolean)
    const rawLeakCount = Number(item.leak_count ?? item.leakCount)
    const rawFindingsCount = Number(item.findings_count ?? item.findingsCount)

    normalized.push({
      code,
      label: CHECK_LABELS[code] || code,
      status: normalizeVerificationStatus(item.status) || 'INCONCLUSIVE',
      leakCount: Number.isFinite(rawLeakCount) && rawLeakCount >= 0 ? Math.trunc(rawLeakCount) : 0,
      findingsCount:
        Number.isFinite(rawFindingsCount) && rawFindingsCount >= 0
          ? Math.trunc(rawFindingsCount)
          : findings.length,
      findings,
    })
  }

  if (normalized.length === 0) return null

  normalized.sort((a, b) => {
    const idxA = PRIORITY_CHECK_CODES.indexOf(a.code)
    const idxB = PRIORITY_CHECK_CODES.indexOf(b.code)
    if (idxA !== -1 && idxB !== -1) return idxA - idxB
    if (idxA !== -1) return -1
    if (idxB !== -1) return 1
    return a.code.localeCompare(b.code)
  })

  return normalized
}

export function resolveEffectiveDlpStatus(matchingExport, matchingVerification) {
  const exportStatus = normalizeVerificationStatus(matchingExport?.verificationStatus)
  const reportStatus = normalizeVerificationStatus(matchingVerification?.overallStatus)
  const checks = extractVerificationChecks(matchingVerification) || []

  if (!exportStatus && !reportStatus && checks.length === 0) {
    return null
  }

  const allStatuses = [exportStatus, reportStatus, ...checks.map((c) => c.status)].filter(Boolean)
  if (allStatuses.includes('FAIL')) return 'FAIL'
  if (allStatuses.includes('INCONCLUSIVE')) return 'INCONCLUSIVE'

  if (
    !matchingExport ||
    !matchingVerification ||
    !matchingVerification.exportId ||
    matchingVerification.exportId !== matchingExport.exportId
  ) {
    return 'INCONCLUSIVE'
  }

  return 'PASS'
}

function combineStatusesFailClosed(statuses) {
  const valid = statuses.filter(Boolean)
  if (valid.length === 0) return null
  if (valid.includes('FAIL')) return 'FAIL'
  if (valid.includes('INCONCLUSIVE')) return 'INCONCLUSIVE'
  return 'PASS'
}

export function deriveDlpSummaryRowStatuses({
  matchingExport = null,
  matchingVerification = null,
  effectiveStatus = null,
  checks = null,
} = {}) {
  if (!effectiveStatus) {
    return { row1: null, row2: null, row3: null }
  }

  const checkList = Array.isArray(checks) ? checks : extractVerificationChecks(matchingVerification) || []
  const byCode = new Map(checkList.map((item) => [item.code, item.status]))
  const ver01 = byCode.get('VER-01') || null
  const ver03 = byCode.get('VER-03') || null
  const row3Checks = checkList.filter((item) => item.code !== 'VER-01' && item.code !== 'VER-03')
  const row3Raw = combineStatusesFailClosed(row3Checks.map((item) => item.status))

  if (effectiveStatus !== 'PASS' || !matchingExport || !matchingVerification) {
    const cap = effectiveStatus === 'FAIL' ? 'FAIL' : 'INCONCLUSIVE'
    return {
      row1: ver01 === 'FAIL' ? 'FAIL' : cap,
      row2: ver03 === 'FAIL' ? 'FAIL' : cap,
      row3: row3Raw === 'FAIL' ? 'FAIL' : cap,
    }
  }

  return {
    row1: ver01 || 'PASS',
    row2: ver03 || 'PASS',
    row3: row3Raw || 'PASS',
  }
}

export function formatPageWarning(rawWarning) {
  if (typeof rawWarning !== 'string') return ''
  const cleaned = stripControlChars(rawWarning)
  if (!cleaned) return ''

  if (/^UNMAPPED_ENTITY_SPAN(?:\s*:.*)?$/i.test(cleaned)) {
    return 'Phát hiện thực thể PII chưa ánh xạ được tọa độ — vui lòng kiểm tra trực quan trang này.'
  }

  const upper = cleaned.toUpperCase()
  if (Object.hasOwn(PAGE_WARNING_MESSAGES, upper)) {
    return PAGE_WARNING_MESSAGES[upper]
  }

  return cleaned.slice(0, MAX_WARNING_LENGTH)
}
