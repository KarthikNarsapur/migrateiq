import { describeError, type ErrorContext } from "../messages";

export function ErrorNotice({
  error,
  context = "default",
}: {
  readonly error: unknown;
  readonly context?: ErrorContext;
}) {
  const message = describeError(error, context);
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
