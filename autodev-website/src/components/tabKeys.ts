export function tabKeys(event: KeyboardEvent, index: number, count: number, change: (next: number) => void) {
  const offsets: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }
  let next: number
  if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = count - 1
  else if (event.key in offsets) next = (index + offsets[event.key]! + count) % count
  else return
  event.preventDefault()
  change(next)
  const list = (event.currentTarget as HTMLElement).parentElement
  list?.querySelectorAll<HTMLElement>('[role=tab]')[next]?.focus()
}
