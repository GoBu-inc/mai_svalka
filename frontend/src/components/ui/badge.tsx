import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-[2px] border px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] transition-colors",
  {
    variants: {
      variant: {
        default: "border-mai/40 bg-mai/15 text-cyan",
        secondary: "border-line bg-surface-2 text-ink-muted",
        outline: "border-line bg-transparent text-ink-dim",
        destructive: "border-signal-red/40 bg-signal-red/10 text-signal-red",
        success: "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald",
        warning: "border-signal-amber/40 bg-signal-amber/10 text-signal-amber",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}

export { Badge, badgeVariants };
