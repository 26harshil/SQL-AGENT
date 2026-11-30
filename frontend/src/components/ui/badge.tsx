import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium transition-colors",
  {
    variants: {
      variant: {
        default: "border-transparent bg-[var(--primary)]/15 text-[var(--primary)]",
        accent: "border-[var(--accent)]/30 bg-[var(--accent)]/10 text-[var(--accent)]",
        success: "border-[var(--success)]/30 bg-[var(--success)]/15 text-[var(--success)]",
        warning: "border-[var(--warning)]/30 bg-[var(--warning)]/15 text-[var(--warning)]",
        destructive: "border-[var(--error)]/30 bg-[var(--error)]/15 text-[var(--error)]",
        outline: "border-[var(--border)] text-[var(--text-secondary)]",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

export interface BadgeProps extends React.HTMLAttributes<HTMLDivElement>, VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <div className={cn(badgeVariants({ variant }), className)} {...props} />;
}
