import { useState } from 'react'
import { stampName, statusNames } from './regionHelpers'
import {
  ALL_GROUPS,
  GROUP_BY_ID,
  SOURCE_LABELS,
  formatResolutionReason,
  formatUncalibratedScore,
} from './taxonomy'

export default function EntitySidebar({
  entities,
  pageCount,
  selected,
  activeGroup,
  reviewedPages,
  onSelectGroup,
  onSelectRegion,
  onDecideRegion,
  onKeepOrDeleteRegion,
  onBulkGroupAction,
  rowsRef,
  hideButtonRef,
  keepButtonRef,
}) {
  const [pendingBulkConfirm, setPendingBulkConfirm] = useState(null)

  const filtered =
    activeGroup === 'ALL'
      ? entities
      : entities.filter((item) => item.canonicalGroup === activeGroup)

  const index = entities.findIndex((item) => item.id === selected)
  const entity = index >= 0 ? entities[index] : null
  const manual = Boolean(entity && entity.provenance === 'manual')
  const hidden = Boolean(entity && entity.status === 'accepted')

  const countsByGroup = { ALL: entities.length }
  for (const g of ALL_GROUPS) countsByGroup[g.id] = 0
  for (const item of entities) {
    countsByGroup[item.canonicalGroup] = (countsByGroup[item.canonicalGroup] || 0) + 1
  }

  const canBulkHide = filtered.some((item) => item.status !== 'accepted')
  const bulkKeepCandidates =
    activeGroup === 'ALL'
      ? []
      : filtered.filter((item) => item.provenance !== 'manual' && item.status !== 'rejected')
  const canBulkKeep = activeGroup !== 'ALL' && bulkKeepCandidates.length > 0

  function handleSelectGroup(groupId) {
    setPendingBulkConfirm(null)
    onSelectGroup(groupId)
  }

  function handleBulkKeepClick() {
    if (!canBulkKeep) return
    const affectedPages = Array.from(new Set(bulkKeepCandidates.map((item) => item.pageNumber))).sort(
      (a, b) => a - b,
    )
    const touchesConfirmed = affectedPages.some((p) => Boolean(reviewedPages?.[p]))
    if (affectedPages.length > 1 || touchesConfirmed) {
      setPendingBulkConfirm({
        groupId: activeGroup,
        groupLabel: GROUP_BY_ID[activeGroup]?.label || activeGroup,
        affectedPages,
        count: bulkKeepCandidates.length,
      })
      return
    }
    onBulkGroupAction(activeGroup, 'rejected')
  }

  return (
    <aside className="studio-inspector" aria-label="Bảng quyết định PII">
      <div className="inspector-summary">
        <strong className="inspector-heading">Kiểm duyệt theo trường</strong>
        <div className="inspector-counters">
          <div className="counter-cell">
            <div id="cntPending" className="num count-pending">
              {entities.filter((item) => item.status === 'pending').length}
            </div>
            <div className="counter-label">Chờ duyệt</div>
          </div>
          <div className="counter-cell">
            <div id="cntAccepted" className="num count-accepted">
              {entities.filter((item) => item.status === 'accepted').length}
            </div>
            <div className="counter-label">Đã ẩn</div>
          </div>
          <div className="counter-cell">
            <div id="cntRejected" className="num count-rejected">
              {entities.filter((item) => item.status === 'rejected').length}
            </div>
            <div className="counter-label">Giữ nguyên</div>
          </div>
        </div>
      </div>

      <div className="inspector-filters" aria-label="Lọc theo 6 nhóm thông tin">
        <div id="groupFilterBar" className="group-filter-bar">
          <button
            type="button"
            data-group="ALL"
            aria-pressed={activeGroup === 'ALL'}
            className={activeGroup === 'ALL' ? 'chip chip--active group-chip' : 'chip group-chip'}
            onClick={() => handleSelectGroup('ALL')}
          >
            Tất cả ({countsByGroup.ALL})
          </button>
          {ALL_GROUPS.map((group) => (
            <button
              type="button"
              key={group.id}
              data-group={group.id}
              aria-pressed={activeGroup === group.id}
              className={
                activeGroup === group.id ? 'chip chip--active group-chip' : 'chip group-chip'
              }
              onClick={() => handleSelectGroup(group.id)}
            >
              <span
                className="group-swatch"
                style={{ background: group.color }}
                aria-hidden="true"
              />
              {group.label} ({countsByGroup[group.id] || 0})
            </button>
          ))}
        </div>

        <div className="bulk-group-actions">
          <button
            type="button"
            id="bulkHideGroupBtn"
            className="btn btn--secondary btn--sm"
            disabled={!canBulkHide}
            onClick={() => {
              setPendingBulkConfirm(null)
              onBulkGroupAction(activeGroup, 'accepted')
            }}
          >
            {activeGroup === 'ALL' ? 'Ẩn toàn bộ hồ sơ' : 'Ẩn cả nhóm'}
          </button>
          <button
            type="button"
            id="bulkKeepGroupBtn"
            className="btn btn--secondary btn--sm"
            disabled={!canBulkKeep}
            title={
              activeGroup === 'ALL'
                ? 'Hãy chọn 1 trong 6 nhóm cụ thể trước khi giữ nguyên hàng loạt'
                : 'Giữ nguyên toàn bộ vùng tự động của nhóm đang lọc trên mọi trang'
            }
            onClick={handleBulkKeepClick}
          >
            Giữ nguyên cả nhóm
          </button>
        </div>

        {pendingBulkConfirm && (
          <div id="bulkConfirmBar" className="bulk-confirm-bar" role="alertdialog" aria-label="Xác nhận giữ nguyên hàng loạt">
            <p>
              Giữ nguyên <strong>{pendingBulkConfirm.count}</strong> vùng nhóm{' '}
              <strong>{pendingBulkConfirm.groupLabel}</strong> trên trang{' '}
              {pendingBulkConfirm.affectedPages.join(', ')}? Dấu xác nhận các trang này sẽ tự động
              hủy để bạn kiểm tra lại.
            </p>
            <div className="bulk-confirm-actions">
              <button
                type="button"
                id="confirmBulkKeepBtn"
                className="btn btn--primary btn--sm"
                onClick={() => {
                  const targetGroup = pendingBulkConfirm.groupId
                  setPendingBulkConfirm(null)
                  onBulkGroupAction(targetGroup, 'rejected')
                }}
              >
                Xác nhận giữ nhóm
              </button>
              <button
                type="button"
                id="cancelBulkKeepBtn"
                className="btn btn--ghost btn--sm"
                onClick={() => setPendingBulkConfirm(null)}
              >
                Hủy
              </button>
            </div>
          </div>
        )}
      </div>

      <section className="field-detail" aria-label="Chi tiết trường đang chọn">
        <div className="field-detail-header">
          <h2 id="detailName">{entity ? entity.label : 'Chưa chọn vùng nào'}</h2>
          {entity && (
            <span
              className="badge badge--neutral"
              style={{ borderColor: GROUP_BY_ID[entity.canonicalGroup]?.color }}
            >
              {GROUP_BY_ID[entity.canonicalGroup]?.label || entity.canonicalGroup}
            </span>
          )}
        </div>
        <p id="detailSource">
          {entity
            ? `${formatUncalibratedScore(entity)} · Nguồn: ${SOURCE_LABELS[entity.source] || entity.source} · ${statusNames[entity.status]}`
            : 'Không có vùng được chọn'}
        </p>
        {entity && (
          <p id="detailAttribution" className="detail-attribution">
            {formatResolutionReason(entity.resolutionReason)}
            {entity.modelVersion ? ` (${entity.modelVersion})` : ''}
          </p>
        )}
        <div id="detailValue" className={hidden ? 'protected' : ''}>
          {entity
            ? hidden
              ? stampName(entity, index)
              : entity.text || '[Nội dung gốc đã ẩn]'
            : 'Chọn vùng trong danh sách hoặc bật Khoanh vùng để thêm vùng che thủ công.'}
        </div>
        <div className="field-actions">
          <button
            type="button"
            className="btn btn--primary"
            id="hideField"
            ref={hideButtonRef}
            disabled={!entity || hidden}
            onClick={() => onDecideRegion('accepted')}
          >
            Ẩn giá trị <kbd className="kbd-hint studio-kbd">A</kbd>
          </button>
          <button
            type="button"
            className={hidden || manual ? 'btn btn--primary' : 'btn btn--secondary'}
            id="keepField"
            ref={keepButtonRef}
            disabled={!entity || (!manual && entity.status === 'rejected')}
            onClick={onKeepOrDeleteRegion}
          >
            {manual ? 'Xóa vùng che' : hidden ? 'Bỏ che' : 'Giữ nguyên'}{' '}
            <kbd className="kbd-hint studio-kbd">{manual ? 'Del' : 'X'}</kbd>
          </button>
        </div>
      </section>

      <div id="entityList" aria-label="Các trường trên trang">
        {filtered.map((item) => {
          const globalIdx = entities.findIndex((entry) => entry.id === item.id)
          const groupMeta = GROUP_BY_ID[item.canonicalGroup]
          return (
            <button
              type="button"
              key={item.id}
              data-entity-row={item.id}
              ref={(node) => {
                rowsRef.current[item.id] = node
              }}
              className="field-line"
              aria-pressed={item.id === selected}
              onClick={() => onSelectRegion(item.id)}
            >
              <span>{String(globalIdx + 1).padStart(2, '0')}</span>
              <span>
                {item.label}
                {groupMeta && (
                  <small className="field-group-tag" style={{ color: groupMeta.color }}>
                    {' '}
                    · {groupMeta.stamp}
                  </small>
                )}
                {pageCount > 1 && <small> · Tr. {item.pageNumber}</small>}
              </span>
              <span>{statusNames[item.status]}</span>
            </button>
          )
        })}
        {filtered.length === 0 && (
          <p id="entityListEmpty" className="field-line" role="status">
            <span>—</span>
            <span>
              {entities.length === 0
                ? 'Không có gợi ý tự động'
                : 'Không có vùng nào thuộc nhóm đang lọc'}
            </span>
            <span>0 vùng</span>
          </p>
        )}
      </div>
    </aside>
  )
}
