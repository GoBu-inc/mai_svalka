import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-[3px] text-sm font-medium transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60 disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default:
          "bg-primary text-primary-foreground font-semibold hover:bg-mai-hover shadow-[0_0_24px_rgba(14,165,233,0.28)]",
        destructive:
          "border border-signal-red/40 bg-signal-red/10 text-signal-red font-semibold hover:bg-signal-red/20",
        outline:
          "border border-line bg-transparent text-ink hover:border-line-strong hover:bg-surface-2",
        secondary:
          "border border-line bg-surface-2 text-ink hover:border-line-strong hover:bg-surface-hover",
        ghost: "text-ink-muted hover:bg-surface-2 hover:text-ink",
        link: "text-cyan underline-offset-4 hover:underline",
      },
      size: {
        default: "min-h-[40px] px-4 py-2",
        sm: "min-h-[36px] px-3 py-1.5 text-xs",
        xs: "min-h-[30px] px-2.5 py-1 text-xs",
        lg: "min-h-[44px] px-6 py-2.5 text-sm",
        icon: "h-10 w-10 p-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";

export { Button, buttonVariants };
