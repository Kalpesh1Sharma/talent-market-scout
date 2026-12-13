import * as Dialog from '@radix-ui/react-dialog'
import { CircleAlert, Info, X } from 'lucide-react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { useRef } from 'react'
import { SignalArt } from './SignalArt'

export const label = (value: string) => value.replaceAll('_', ' ').replace(/^./, (first) => first.toUpperCase())
export const number = new Intl.NumberFormat('en').format
export const percent = (value: number) => new Intl.NumberFormat('en', { style: 'percent', maximumFractionDigits: 1 }).format(value)
export function date(value: string) {
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? 'Unavailable' : new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeZone: 'UTC' }).format(parsed)
}

export function Button({ variant = 'primary', className = '', children, end, ...props }: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'quiet' | 'danger'
  end?: ReactNode
}) {
  return <button type="button" {...props} className={`button button-${variant}${end ? ' button-signature' : ''} ${className}`}>
    {end ? <><span className="button-label">{children}</span><span className="button-end" aria-hidden="true">{end}</span></> : children}
  </button>
}

export function Notice({ children, danger, title }: { children: ReactNode, danger?: boolean, title?: string }) {
  const Icon = danger ? CircleAlert : Info
  return <div className={`notice ${danger ? 'notice-error' : ''}`} role={danger ? 'alert' : 'status'}>
    <Icon aria-hidden="true" size={18} />
    <div>{title && <strong>{title}</strong>}<div>{children}</div></div>
  </div>
}

export function Loading({ children }: { children: ReactNode }) {
  return <div className="loading" role="status"><SignalArt variant="compact" /><span>{children}</span></div>
}

export function PageIntro({ title, subtitle, kicker, accent }: { title: string, subtitle: string, kicker?: string, accent?: string }) {
  return <header className="page-intro">
    {kicker && <p className="eyebrow">{kicker}</p>}
    <h1>{title}{accent && <> <em>{accent}</em></>}</h1>
    <p className="intro-subtitle">{subtitle}</p>
  </header>
}

export function useSingleFlight() {
  const busy = useRef(false)
  return async (action: () => Promise<unknown>) => {
    if (busy.current) return
    busy.current = true
    try { await action() } finally { busy.current = false }
  }
}

export function Modal({ title, description, children, trigger, drawer = false, open, onOpenChange }: {
  title: string
  description?: string
  children: ReactNode
  trigger: ReactNode
  drawer?: boolean
  open?: boolean
  onOpenChange?: (open: boolean) => void
}) {
  return <Dialog.Root open={open} onOpenChange={onOpenChange}>
    <Dialog.Trigger asChild>{trigger}</Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className={drawer ? 'dialog-drawer' : 'dialog-content'}
        {...(!description && { 'aria-describedby': undefined })}>
        <Dialog.Title className={drawer ? 'sr-only' : 'dialog-title'}>{title}</Dialog.Title>
        {description && <Dialog.Description className="muted">{description}</Dialog.Description>}
        <Dialog.Close asChild><button className="icon-button dialog-close" type="button" aria-label="Close"><X size={20} /></button></Dialog.Close>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}
