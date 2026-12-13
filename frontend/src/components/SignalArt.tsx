import { useId } from 'react'

export function SignalArt({ variant = 'research' }: { variant?: 'research' | 'brief' | 'compact' }) {
  const archClip = useId()

  if (variant === 'compact') {
    return <svg className="signal-compact" aria-hidden="true" focusable="false" viewBox="0 0 48 48" fill="none">
      <rect width="48" height="48" fill="var(--ink)" />
      <path d="M6 6h18v36C14 42 6 34 6 24V6Z" fill="var(--sea)" />
      <path d="M24 42V24h18c0 10-8 18-18 18Z" fill="var(--ceramic)" />
      <path d="M10 24h14M13 31a13 13 0 0 0 11 8M13 17a13 13 0 0 1 11-8" stroke="var(--ink)" />
      <circle className="signal-point" cx="35" cy="13" r="7" fill="var(--coral)" />
    </svg>
  }

  if (variant === 'brief') {
    const arch = 'M18 198a174 174 0 0 1 348 0H18Z'
    const arcs = 'M111 198C154 120 258 56 460 46M146 198C197 131 298 74 460 71M186 198C240 143 330 99 460 96M231 198C284 156 359 126 460 121M282 198C330 170 390 152 460 146M340 198C377 184 417 175 460 171'
    return <svg className="signal-art" aria-hidden="true" focusable="false" viewBox="0 0 470 210" fill="none">
      <defs><clipPath id={archClip}><path d={arch} /></clipPath></defs>
      <path d={arch} fill="var(--sea)" />
      <path d="M192 24a174 174 0 0 1 174 174H192V24Z" fill="var(--ceramic)" />
      <path d="M84 198a108 108 0 0 1 108-108v108H84Z" fill="var(--ink)" />
      <path d="M192 90a108 108 0 0 1 108 108H192V90Z" fill="var(--coral)" />
      <path d={arcs} stroke="var(--ink)" strokeOpacity=".43" />
      <path d={arcs} clipPath={`url(#${archClip})`} stroke="var(--paper)" strokeWidth="1.2" />
      <circle cx="398" cy="39" r="22" fill="var(--apricot)" />
      <path d="M18 198h442" stroke="var(--ink)" stroke-width="1" />
    </svg>
  }

  return <svg className="signal-art" aria-hidden="true" focusable="false" viewBox="0 0 480 330" fill="none">
    <path d="M52 286V156a134 134 0 0 1 268 0v130H52Z" fill="var(--sea)" />
    <path d="M186 22a134 134 0 0 1 134 134H186V22Z" fill="var(--ceramic)" />
    <path d="M52 286a134 134 0 0 1 134-134v134H52Z" fill="var(--ink)" />
    <path d="M186 152a134 134 0 0 1 134 134H186V152Z" fill="var(--coral)" />
    <path d="M186 286h54v-29h52v-29h52v-29h52v-29h53v116H186Z" fill="var(--ceramic)" />
    <path d="M240 286v-29h52v-29h52v-29h52v-29h53M292 286v-29m52 29v-58m52 58v-87" stroke="var(--ink)" stroke-width="1" />
    <circle cx="365" cy="108" r="52" fill="var(--apricot)" />
    <path d="M17 70h73M17 80h62M17 90h53M17 100h46M17 110h39M52 286h397" stroke="var(--ink)" />
    <path d="M72 286a114 114 0 0 1 114-114M93 286a93 93 0 0 1 93-93M114 286a72 72 0 0 1 72-72" stroke="var(--sea)" stroke-width="1.1" />
    <circle cx="152" cy="220" r="7" fill="var(--coral)" />
  </svg>
}
