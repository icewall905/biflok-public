// Form fields: one label wrapper and the input kinds every card uses.
import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";

export function Field({ label, hint, error, children, className }: {
  label: ReactNode;
  hint?: ReactNode;
  error?: string;
  children: ReactNode;
  className?: string;
}) {
  return <label className={className ? `field ${className}` : "field"}>
    <span className="field-label">{label}</span>
    {children}
    {hint && <span className="field-hint">{hint}</span>}
    {error && <span className="field-error" role="alert">{error}</span>}
  </label>;
}

type TextFieldProps = {
  label: ReactNode;
  value: string;
  onChange: (value: string) => void;
  hint?: ReactNode;
  error?: string;
} & Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type">;

export function TextField({ label, value, onChange, hint, error, ...rest }: TextFieldProps) {
  return <Field label={label} hint={hint} error={error}>
    <input {...rest} value={value} onChange={event => onChange(event.target.value)} />
  </Field>;
}

export function NumberField({ label, value, onChange, hint, error, min, max, step, ...rest }: {
  label: ReactNode;
  value: number | null;
  onChange: (value: number | null) => void;
  hint?: ReactNode;
  error?: string;
  min?: number;
  max?: number;
  step?: number;
} & Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type" | "min" | "max" | "step">) {
  return <Field label={label} hint={hint} error={error}>
    <input {...rest} type="number" min={min} max={max} step={step} value={value ?? ""}
      onChange={event => onChange(event.target.value === "" ? null : Number(event.target.value))} />
  </Field>;
}

export type Option = { value: string; label: string };

export function SelectField({ label, value, onChange, options, hint, error, disabled, ...rest }: {
  label: ReactNode;
  value: string;
  onChange: (value: string) => void;
  options: readonly (Option | string)[];
  hint?: ReactNode;
  error?: string;
} & Omit<SelectHTMLAttributes<HTMLSelectElement>, "value" | "onChange">) {
  return <Field label={label} hint={hint} error={error}>
    <select {...rest} disabled={disabled} value={value} onChange={event => onChange(event.target.value)}>
      {options.map(option => {
        const item = typeof option === "string" ? { value: option, label: option } : option;
        return <option key={item.value} value={item.value}>{item.label}</option>;
      })}
    </select>
  </Field>;
}

export function Checkbox({ label, checked, onChange, hint, disabled }: {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  return <label className="check">
    <input type="checkbox" checked={checked} disabled={disabled} onChange={event => onChange(event.target.checked)} />
    <span>{label}{hint && <span className="field-hint">{hint}</span>}</span>
  </label>;
}

export function Toggle({ label, checked, onChange, hint, disabled }: {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  return <label className="toggle">
    <input type="checkbox" role="switch" checked={checked} disabled={disabled}
      onChange={event => onChange(event.target.checked)} />
    <span>{label}{hint && <span className="field-hint">{hint}</span>}</span>
  </label>;
}

/** A stored secret: leave the field blank to keep what is stored, or remove it outright. */
export function SecretField({ label, value, onChange, stored, onClear, clearing = false, canStore = true,
  disabled = false, hint }: {
  label: ReactNode;
  value: string;
  onChange: (value: string) => void;
  stored: boolean;
  onClear?: () => void;
  clearing?: boolean;
  canStore?: boolean;
  disabled?: boolean;
  hint?: ReactNode;
}) {
  return <Field label={label} hint={hint}>
    <input type="password" value={value} autoComplete="off" maxLength={4096} disabled={disabled || !canStore}
      placeholder={stored ? "Stored secret (leave blank to keep)" : "Secret"}
      onChange={event => onChange(event.target.value)} />
    {stored && onClear && <span className="button-line">
      <button type="button" className="secondary" disabled={disabled || clearing || !canStore} onClick={onClear}>
        {clearing ? "Removing…" : "Remove stored secret"}
      </button>
    </span>}
  </Field>;
}
