import { describeError, type ErrorContext } from "../messages";
import { Notice } from "./Notice";

export function ErrorNotice({
  error,
  context = "default",
}: {
  readonly error: unknown;
  readonly context?: ErrorContext;
}) {
  const message = describeError(error, context);
  return (
    <Notice tone="error">
      <p>{message.text}</p>
      {message.correlationId !== null && (
        <p className="muted">
          Reference: <code>{message.correlationId}</code>
        </p>
      )}
    </Notice>
  );
}
