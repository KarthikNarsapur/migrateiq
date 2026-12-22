import type { ReactNode } from "react";
import { AlertIcon } from "../landing/icons";

/** A boxed message. An error is announced (role="alert"); a plain one is not. */
export function Notice({
  tone = "plain",
  id,
  children,
}: {
  readonly tone?: "plain" | "error";
  readonly id?: string;
  readonly children: ReactNode;
}) {
  const error = tone === "error";
  return (
    <div id={id} className={error ? "notice notice-error" : "notice"} role={error ? "alert" : undefined}>
      <AlertIcon />
      <div className="notice-body">{children}</div>
    </div>
  );
}
