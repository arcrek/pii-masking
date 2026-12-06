import { useEffect, useRef, useState } from 'react'
import {
  clampResizedRect,
  moveRect,
  normalizeRect,
  stampName,
  statusNames,
} from './regionHelpers'
import { GROUP_BY_ID } from './taxonomy'

const CORNERS = ['nw', 'ne', 'sw', 'se']

function rectsEqual(a, b) {
  return (
    Array.isArray(a) &&
    Array.isArray(b) &&
    a.length === 4 &&
    b.length === 4 &&
    a[0] === b[0] &&
    a[1] === b[1] &&
    a[2] === b[2] &&
    a[3] === b[3]
  )
}

function cornerPosition([x0, y0, x1, y1], handle) {
  return [handle.includes('w') ? x0 : x1, handle.includes('n') ? y0 : y1]
}

function clientToPdfPoint(svgEl, event, visualWidth, visualHeight) {
  if (!svgEl) return null
  const ctm = svgEl.getScreenCTM()
  if (!ctm) return null
  const pt = new DOMPoint(event.clientX, event.clientY).matrixTransform(ctm.inverse())
  return [
    Math.max(0, Math.min(visualWidth, Math.round(pt.x * 10) / 10)),
    Math.max(0, Math.min(visualHeight, Math.round(pt.y * 10) / 10)),
  ]
}

function RegionOverlay({
  region,
  globalIndex,
  active,
  stamp,
  drawing,
  liveRect,
  onSelect,
  onStartManualMove,
  onStartManualResize,
}) {
  const rects = liveRect ? [liveRect] : region.visualRects || []
  const hidden = region.status === 'accepted'
  const woven = hidden && stamp === 'weave'
  const manual = region.provenance === 'manual'
  const label = stampName(region, globalIndex)
  const groupMeta = GROUP_BY_ID[region.canonicalGroup]
  const groupColor = groupMeta?.color || '#865139'
  const groupSoft = groupMeta?.soft || 'rgba(167, 119, 73, 0.10)'
  const canDragManual = !drawing && active && manual && rects.length === 1

  function handleKeyDown(event) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onSelect(region.id)
    }
  }

  return (
    <g
      className={canDragManual ? 'sheet-field manual-drag-target' : 'sheet-field'}
      data-region-id={region.id}
      role="button"
      tabIndex={0}
      aria-pressed={active}
      aria-label={`${label}, ${statusNames[region.status]}`}
      onClick={(event) => {
        if (drawing) return
        event.stopPropagation()
        onSelect(region.id)
      }}
      onKeyDown={handleKeyDown}
      onPointerDown={(event) => {
        if (!canDragManual) return
        onStartManualMove(event, region, rects[0])
      }}
    >
      {rects.map((rect, rectIndex) => {
        const [x0, y0, x1, y1] = rect
        const width = Math.max(0, x1 - x0)
        const height = Math.max(0, y1 - y0)
        return (
          <g key={rectIndex}>
            <rect
              className="region-box"
              x={x0}
              y={y0}
              width={width}
              height={height}
              rx="2"
              fill={
                woven
                  ? 'url(#paperWeave)'
                  : hidden
                    ? '#e4ece3'
                    : region.status === 'pending'
                      ? groupSoft
                      : 'rgba(115, 118, 111, 0.06)'
              }
            />
            {hidden && !woven && (
              <rect
                x={x0}
                y={y0}
                width={Math.min(10, width)}
                height={height}
                fill="url(#paperWeave)"
              />
            )}
            {hidden && !woven && rectIndex === 0 && width >= 46 && height >= 9 && (
              <text
                x={x0 + 13}
                y={y0 + height / 2}
                dominantBaseline="central"
                fontSize={Math.min(9.5, Math.max(7.5, height * 0.72))}
                fill="#36554b"
              >
                {label}
              </text>
            )}
            {region.status === 'pending' && (
              <path
                d={`M${x0} ${y1}h${width}`}
                stroke={groupColor}
                strokeWidth="1.2"
                strokeDasharray="2 2"
              />
            )}
            {(active || (!hidden && manual) || region.status === 'rejected') && (
              <rect
                x={x0 - 0.5}
                y={y0 - 0.5}
                width={width + 1}
                height={height + 1}
                rx="2.5"
                fill="none"
                stroke={active ? groupColor : '#85877e'}
                strokeWidth={active ? 1.6 : 0.9}
                strokeDasharray={region.status === 'rejected' && !active ? '3 2' : undefined}
              />
            )}
          </g>
        )
      })}

      {canDragManual &&
        CORNERS.map((handle) => {
          const [cx, cy] = cornerPosition(rects[0], handle)
          return (
            <rect
              key={handle}
              className="resize-handle"
              data-handle={handle}
              x={cx - 5}
              y={cy - 5}
              width={10}
              height={10}
              rx="1.5"
              onClick={(event) => event.stopPropagation()}
              onPointerDown={(event) => onStartManualResize(event, region, rects[0], handle)}
            />
          )
        })}
    </g>
  )
}

export default function PageViewerCanvas({
  page,
  regions,
  allRegions,
  selected,
  select,
  stamp,
  drawing,
  finish,
  setCursor,
  onUpdateRegionRects,
  zoom = 1,
  viewRotation = 0,
  baseScale = 1,
}) {
  const svgRef = useRef(null)
  const interactionRef = useRef(null)
  const [drawBox, setDrawBox] = useState(null)
  const [editPreview, setEditPreview] = useState(null)

  useEffect(() => {
    if (!drawing) {
      if (interactionRef.current?.mode === 'draw') interactionRef.current = null
      setDrawBox(null)
    }
  }, [drawing])

  const scale = baseScale * zoom
  const stageW = Math.round(page.visualWidth * scale * 10) / 10
  const stageH = Math.round(page.visualHeight * scale * 10) / 10
  const normRot = ((viewRotation % 360) + 360) % 360
  const swapped = normRot % 180 === 90
  const frameW = swapped ? stageH : stageW
  const frameH = swapped ? stageW : stageH

  function handlePointerDown(event) {
    if (!drawing || !event.isPrimary || event.button !== 0) return
    const pt = clientToPdfPoint(svgRef.current, event, page.visualWidth, page.visualHeight)
    if (!pt) return
    interactionRef.current = { mode: 'draw', startPoint: pt }
    svgRef.current?.setPointerCapture(event.pointerId)
    setDrawBox([pt[0], pt[1], pt[0], pt[1]])
  }

  function startManualMove(event, region, rect) {
    if (drawing || !event.isPrimary || event.button !== 0) return
    event.stopPropagation()
    const pt = clientToPdfPoint(svgRef.current, event, page.visualWidth, page.visualHeight)
    if (!pt) return
    interactionRef.current = {
      mode: 'move',
      regionId: region.id,
      startPoint: pt,
      originRect: rect,
    }
    svgRef.current?.setPointerCapture(event.pointerId)
    setEditPreview({ regionId: region.id, rect })
  }

  function startManualResize(event, region, rect, handle) {
    if (drawing || !event.isPrimary || event.button !== 0) return
    event.stopPropagation()
    interactionRef.current = {
      mode: 'resize',
      regionId: region.id,
      handle,
      anchorRect: rect,
    }
    svgRef.current?.setPointerCapture(event.pointerId)
    setEditPreview({ regionId: region.id, rect })
  }

  function handlePointerMove(event) {
    if (!event.isPrimary) return
    const pt = clientToPdfPoint(svgRef.current, event, page.visualWidth, page.visualHeight)
    if (!pt) return
    setCursor([Math.round(pt[0]), Math.round(pt[1])])

    const op = interactionRef.current
    if (!op) return

    if (op.mode === 'draw') {
      const box = normalizeRect(
        [op.startPoint[0], op.startPoint[1], pt[0], pt[1]],
        page.visualWidth,
        page.visualHeight,
        { enforceMin: false },
      )
      if (box) setDrawBox(box)
    } else if (op.mode === 'move') {
      const next = moveRect(
        op.originRect,
        pt[0] - op.startPoint[0],
        pt[1] - op.startPoint[1],
        page.visualWidth,
        page.visualHeight,
      )
      if (next) setEditPreview({ regionId: op.regionId, rect: next })
    } else if (op.mode === 'resize') {
      const next = clampResizedRect(
        op.anchorRect,
        op.handle,
        pt,
        page.visualWidth,
        page.visualHeight,
      )
      if (next) setEditPreview({ regionId: op.regionId, rect: next })
    }
  }

  function handlePointerUp(event) {
    if (!event.isPrimary) return
    const op = interactionRef.current
    if (!op) return
    const pt = clientToPdfPoint(svgRef.current, event, page.visualWidth, page.visualHeight)
    interactionRef.current = null

    if (op.mode === 'draw') {
      setDrawBox(null)
      const rect = pt
        ? normalizeRect(
            [op.startPoint[0], op.startPoint[1], pt[0], pt[1]],
            page.visualWidth,
            page.visualHeight,
            { enforceMin: true },
          )
        : null
      finish(rect)
    } else if (op.mode === 'move') {
      const finalRect = pt
        ? moveRect(
            op.originRect,
            pt[0] - op.startPoint[0],
            pt[1] - op.startPoint[1],
            page.visualWidth,
            page.visualHeight,
          )
        : op.originRect
      setEditPreview(null)
      if (finalRect && !rectsEqual(finalRect, op.originRect)) {
        onUpdateRegionRects(op.regionId, [finalRect])
      }
    } else if (op.mode === 'resize') {
      const finalRect = pt
        ? clampResizedRect(op.anchorRect, op.handle, pt, page.visualWidth, page.visualHeight)
        : op.anchorRect
      setEditPreview(null)
      if (finalRect && !rectsEqual(finalRect, op.anchorRect)) {
        onUpdateRegionRects(op.regionId, [finalRect])
      }
    }
  }

  function handlePointerCancel() {
    const op = interactionRef.current
    interactionRef.current = null
    setDrawBox(null)
    setEditPreview(null)
    if (op?.mode === 'draw') finish(null)
  }

  const indexById = new Map(allRegions.map((item, idx) => [item.id, idx]))

  return (
    <div
      id="pdfSheetFrame"
      className="pdf-sheet-frame"
      style={{ width: `${frameW}px`, height: `${frameH}px` }}
    >
      <div
        id="pdfSheetRotator"
        className="pdf-sheet-rotator"
        style={{
          width: `${stageW}px`,
          height: `${stageH}px`,
          transform: `translate(-50%, -50%) rotate(${normRot}deg)`,
        }}
      >
        <img
          className="pdf-page-image"
          src={page.previewUrl}
          alt={`Trang ${page.pageNumber}`}
          draggable={false}
        />
        <svg
          ref={svgRef}
          id="studioSvg"
          viewBox={`0 0 ${page.visualWidth} ${page.visualHeight}`}
          role="group"
          className={drawing ? 'drawing' : ''}
          aria-label={`Trang ${page.pageNumber}, chọn một vùng để kiểm duyệt`}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerCancel}
        >
          <defs>
            <pattern id="paperWeave" patternUnits="userSpaceOnUse" width="18" height="12">
              <rect width="18" height="12" fill="#e1e9df" />
              <path
                d="M-9 6 Q-4 -1 0 6 T9 6 T18 6 T27 6 M-9 11 Q-4 4 0 11 T9 11 T18 11 T27 11"
                fill="none"
                stroke="#8baba0"
                strokeWidth=".85"
              />
            </pattern>
          </defs>
          <g id="fieldLayer">
            {regions.map((region) => (
              <RegionOverlay
                key={region.id}
                region={region}
                globalIndex={indexById.get(region.id) ?? 0}
                active={region.id === selected}
                stamp={stamp}
                drawing={drawing}
                liveRect={editPreview?.regionId === region.id ? editPreview.rect : null}
                onSelect={select}
                onStartManualMove={startManualMove}
                onStartManualResize={startManualResize}
              />
            ))}
          </g>
          {drawing && drawBox && (
            <rect
              x={drawBox[0]}
              y={drawBox[1]}
              width={Math.max(0, drawBox[2] - drawBox[0])}
              height={Math.max(0, drawBox[3] - drawBox[1])}
              fill="url(#paperWeave)"
              stroke="#865139"
              pointerEvents="none"
            />
          )}
        </svg>
      </div>
    </div>
  )
}
