// Button and ConfirmButton: the four button kinds and the inline "Are you sure?".
import { useState } from "react";
import type { ButtonHTMLAttributes, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary" | "danger" | "link";

const variantClass: Record<ButtonVariant, string> = {
  primary: "action",
  secondary: "secondary",
  danger: "secondary danger",
  link: "link",
};

export function Button({ variant = "secondary", busy = false, className, type = "button", disabled, children, ...rest }:
  { variant?: ButtonVariant; busy?: boolean } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button {...rest} type={type} className={className ? `${variantClass[variant]} ${className}` : variantClass[variant]}
    disabled={disabled || busy} aria-busy={busy || undefined}>{children}</button>;
}

export function ConfirmButton({ onConfirm, children, confirmLabel = "Are you sure?", cancelLabel = "Cancel",
  variant = "danger", busy = false, className, ...rest }:
  {
    onConfirm: () => void;
    children: ReactNode;
    confirmLabel?: ReactNode;
    cancelLabel?: ReactNode;
    variant?: ButtonVariant;
    busy?: boolean;
  } & Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onClick">) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return <Button {...rest} variant={variant} className={className} busy={busy}
      onClick={() => setAsking(true)}>{children}</Button>;
  }
  return <span className="confirm-line" role="group">
    <Button variant="danger" busy={busy} onClick={() => { setAsking(false); onConfirm(); }}>{confirmLabel}</Button>
    <Button variant="link" disabled={busy} onClick={() => setAsking(false)}>{cancelLabel}</Button>
  </span>;
}
