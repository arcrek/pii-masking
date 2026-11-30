const landing = document.getElementById('lp')
const button = document.getElementById('lp-motion')
const demo = document.getElementById('lp-demo')
const paper = demo.querySelector('.lp-paper')
const watermark = landing.querySelector('.lp-watermark')
const tile = watermark.firstElementChild
const mouseMotion = matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)')
const preferenceKey = 'pii-login-text-motion'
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

landing.addEventListener('pointermove', event => {
  if (!mouseMotion.matches || landing.dataset.motion !== 'on' || event.pointerType !== 'mouse') return
  pointer = event
  if (!frame) frame = requestAnimationFrame(paintPointer)
}, { passive: true })
landing.addEventListener('pointerleave', resetPointer)
window.addEventListener('blur', resetPointer)
window.addEventListener('hashchange', resetPointer)
mouseMotion.addEventListener('change', resetPointer)

function setMotion(enabled) {
  landing.dataset.motion = enabled ? 'on' : 'off'
  button.setAttribute('aria-pressed', String(enabled))
  button.textContent = enabled ? 'Chuyển động · Bật' : 'Chuyển động · Tắt'
  if (!enabled) resetPointer()
}

function readPreference() {
  try { return localStorage.getItem(preferenceKey) !== 'off' }
  catch { return true }
}
setMotion(readPreference())
window.addEventListener('pageshow', () => setMotion(readPreference()))
button.addEventListener('click', () => {
  const enabled = landing.dataset.motion !== 'on'
  setMotion(enabled)
  try { localStorage.setItem(preferenceKey, landing.dataset.motion) }
  catch { /* The preference still applies to this visit. */ }
})

if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver(([entry]) => {
    landing.toggleAttribute('data-hero-hidden', !entry.isIntersecting)
  })
  observer.observe(landing.querySelector('.lp-daylight'))
}
