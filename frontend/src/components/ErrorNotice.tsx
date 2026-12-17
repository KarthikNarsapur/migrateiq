import { describeError } from "../messages";

export function ErrorNotice({ error }: { readonly error: unknown }) {
  const message = describeError(error);
  return (
    <div className="notice notice-error" role="alert">
      <p>{message.text}</p>
      {message.correlationId !== null && (
        <p className="muted">
          Reference: <code>{message.correlationId}</code>
        </p>
      )}
    </div>
  );
}
