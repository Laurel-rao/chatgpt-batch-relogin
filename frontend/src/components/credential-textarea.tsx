import { useMemo, useRef, type ComponentProps, type UIEvent } from "react"

import { Textarea } from "@/components/ui/textarea"
import { credentialLineKind } from "@/lib/credentials"
import { cn } from "@/lib/utils"

type CredentialTextareaProps = Omit<ComponentProps<typeof Textarea>, "children">

export function CredentialTextarea({
  className,
  value,
  onScroll,
  ...props
}: CredentialTextareaProps) {
  const backdropRef = useRef<HTMLDivElement>(null)
  const text = typeof value === "string" ? value : ""
  const lines = useMemo(() => text.split("\n"), [text])

  const syncScroll = (event: UIEvent<HTMLTextAreaElement>) => {
    const backdrop = backdropRef.current
    if (backdrop) {
      backdrop.scrollTop = event.currentTarget.scrollTop
      backdrop.scrollLeft = event.currentTarget.scrollLeft
    }
    onScroll?.(event)
  }

  return (
    <div className="relative">
      <div
        ref={backdropRef}
        aria-hidden
        className="pointer-events-none absolute inset-0 overflow-hidden rounded-lg px-2.5 py-2 font-mono text-sm leading-6 whitespace-pre-wrap break-all"
      >
        {lines.map((line, index) => {
          const kind = credentialLineKind(line)
          return (
            <div
              key={`${index}-${kind}`}
              className={cn(
                "min-h-6 rounded-sm text-transparent",
                kind === "recognized" && "bg-emerald-500/18",
                kind === "ignored" && "bg-amber-500/22"
              )}
            >
              {line || " "}
            </div>
          )
        })}
      </div>
      <Textarea
        {...props}
        value={value}
        spellCheck={false}
        onScroll={syncScroll}
        className={cn(
          "relative min-h-28 bg-transparent font-mono text-sm leading-6 whitespace-pre-wrap break-all dark:bg-transparent",
          className
        )}
      />
    </div>
  )
}
