export function readPreference() {
  try { return localStorage.getItem('pii-login-text-motion') !== 'off' }
  catch { return true }
}

export function attachPaperMotion(landing, enabled) {
  if (!enabled) return
  const demo = landing.querySelector('#lp-demo')
  const paper = demo.querySelector('.lp-paper')
  const watermark = landing.querySelector('.lp-watermark')
  const tile = watermark.firstElementChild
  const mouseMotion = matchMedia('(any-hover: hover) and (any-pointer: fine) and (prefers-reduced-motion: no-preference)')
  let frame = 0
  let pointer

  function resetPointer() {
    cancelAnimationFrame(frame)
    frame = 0
    watermark.classList.remove('is-visible')
    paper.style.rotate = ''
  }

  function paintPointer() {
    frame = 0
    const { clientX, clientY, target } = pointer
    const left = Math.round(clientX - 140)
    const top = Math.round(clientY - 107)
    // Move the reveal window while keeping the repeating engraving in place.
    watermark.style.transform = `translate3d(${left}px, ${top}px, 0)`
    const phase = (offset, size) => ((offset % size) + size) % size
    tile.style.transform = `translate(${-phase(left, 280)}px, ${-phase(top, 214)}px)`
    watermark.classList.add('is-visible')

    if (demo.contains(target)) {
      const bounds = demo.getBoundingClientRect()
      const x = (clientX - bounds.left) / bounds.width - .5
      const y = (clientY - bounds.top) / bounds.height - .5
      paper.style.rotate = `${-y} ${x} 0 ${Math.hypot(x, y) * 7}deg`
    } else {
      paper.style.rotate = ''
    }
  }

  function onPointerMove(event) {
    if (!mouseMotion.matches || landing.dataset.motion !== 'on' || event.pointerType !== 'mouse') return
    pointer = event
    if (!frame) frame = requestAnimationFrame(paintPointer)
  }
  landing.addEventListener('pointermove', onPointerMove, { passive: true })
  landing.addEventListener('pointerleave', resetPointer)
  window.addEventListener('blur', resetPointer)
  window.addEventListener('hashchange', resetPointer)
  mouseMotion.addEventListener('change', resetPointer)

  let observer
  if ('IntersectionObserver' in window) {
    observer = new IntersectionObserver(([entry]) => {
      landing.toggleAttribute('data-hero-hidden', !entry.isIntersecting)
    })
    observer.observe(landing.querySelector('.lp-daylight'))
  }

  return () => {
    resetPointer()
    observer?.disconnect()
    landing.removeEventListener('pointermove', onPointerMove)
    landing.removeEventListener('pointerleave', resetPointer)
    window.removeEventListener('blur', resetPointer)
    window.removeEventListener('hashchange', resetPointer)
    mouseMotion.removeEventListener('change', resetPointer)
  }
}
