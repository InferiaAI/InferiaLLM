import * as React from "react";
import { ChevronDown } from "lucide-react";
import { cn } from "@/lib/utils";

export type SelectProps = React.ComponentPropsWithoutRef<"select">;

/** className sizes the control. The ref and native attributes target the select. */
export const Select = React.forwardRef<HTMLSelectElement, SelectProps>(
  ({ className, ...props }, ref) => {
    const dropdown = !props.multiple && (props.size ?? 1) <= 1;
    return (
      <span className={cn(
        "relative inline-grid w-full min-w-0 max-w-full align-middle text-base sm:text-sm",
        dropdown && "h-11 sm:h-9 [@media(pointer:coarse)]:min-h-11",
        className,
      )}>
        <select
          {...props}
          ref={ref}
          className={cn(
            "peer min-w-0 w-full border border-input bg-background ps-3 text-foreground focus-visible:border-ring disabled:cursor-not-allowed disabled:opacity-60",
            dropdown
              ? "h-full cursor-pointer appearance-none truncate pe-10 forced-colors:appearance-auto forced-colors:pe-3"
              : "py-2 pe-3",
          )}
        />
        {dropdown && (
          <ChevronDown
            aria-hidden="true"
            className="pointer-events-none absolute end-3 top-1/2 size-4 -translate-y-1/2 text-foreground peer-disabled:opacity-60 forced-colors:hidden"
          />
        )}
      </span>
    );
  },
);
Select.displayName = "Select";
