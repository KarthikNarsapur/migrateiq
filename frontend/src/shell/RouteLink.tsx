import type { ComponentProps } from "react";
import { navigate, pathFor, type Route } from "../router";
import { isPlainClick } from "./plainClick";

/** A real link to a page of the app: a plain click stays in the app, any other is the browser's. */
export function RouteLink({
  to,
  ...rest
}: { readonly to: Route } & Pick<ComponentProps<"a">, "className" | "children" | "aria-describedby">) {
  return (
    <a
      {...rest}
      href={pathFor(to)}
      onClick={(event) => {
        if (!isPlainClick(event)) return;
        event.preventDefault();
        navigate(to);
      }}
    />
  );
}
