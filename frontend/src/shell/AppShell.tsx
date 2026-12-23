/**
 * The frame around every signed-in screen: top bar, sidebar menu and the main region.
 *
 * On wide screens the sidebar is always there and the menu button narrows it to icons. On small
 * screens the same element is a modal drawer: opening it moves the focus in and makes the rest of
 * the page inert; Escape, the scrim, the close button and navigation close it and give the focus
 * back. All of this state is in memory only.
 */

import { useEffect, useRef, useState, type ReactNode } from "react";
import { BrandLogo } from "../landing/BrandLogo";
import { CloseIcon, MenuIcon, SignOutIcon } from "../landing/icons";
import { useTheme } from "../landing/theme";
import { ThemeToggle } from "../landing/ThemeToggle";
import { navigate, pathFor, type Route } from "../router";
import type { OptionId, TrackerNotice } from "../tracker/tracker";
import { carriesFiles } from "./fileDrag";
import { MainNav } from "./MainNav";
import { isPlainClick } from "./plainClick";
import { ShellNotices } from "./ShellNotices";
import { useCompact } from "./useCompact";
import "../landing/fonts";

export interface AppShellProps {
  readonly route: Route;
  /** The option of the assessment on the page. Null when there is none, or while its kind is not known. */
  readonly assessmentOption: OptionId | null;
  /** Display only. */
  readonly email: string | null;
  readonly onSignOut: () => void;
  /** The options with an assessment that runs. */
  readonly running: readonly OptionId[];
  readonly notices: readonly TrackerNotice[];
  readonly onNoticeDone: (key: number) => void;
  readonly children: ReactNode;
}

function Account({ email, onSignOut }: Pick<AppShellProps, "email" | "onSignOut">) {
  return (
    <div className="app-account">
      {email !== null && (
        <span className="app-account-email" title={email}>
          <span className="visually-hidden">Signed in as </span>
          {email}
        </span>
      )}
      <button type="button" className="lp-btn btn-secondary" onClick={onSignOut}>
        <SignOutIcon className="icon icon-sm" />
        Sign out
      </button>
    </div>
  );
}

export function AppShell({ route, assessmentOption, email, onSignOut, running, notices, onNoticeDone, children }: AppShellProps) {
  const [theme, toggleTheme] = useTheme();
  const compact = useCompact();
  const [collapsed, setCollapsed] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const main = useRef<HTMLElement>(null);
  // The window grew past the breakpoint with the drawer open: there is no drawer any more.
  if (drawer && !compact) setDrawer(false);
  const open = drawer && compact;
  const rail = collapsed && !compact;
  // Behind the open drawer the page is inert and would not be announced: hold news until it closes.
  const [shownNotices, setShownNotices] = useState(notices);
  if (!open && shownNotices !== notices) setShownNotices(notices);

  useEffect(() => {
    if (!open) return undefined;
    const opener = menuButton.current;
    closeButton.current?.focus();
    const close = (): void => setDrawer(false);
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") close();
    };
    document.addEventListener("keydown", onKey);
    window.addEventListener("popstate", close); // any navigation, the Back button included
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("popstate", close);
      opener?.focus();
    };
  }, [open]);

  // Back and Forward come from the browser (a trusted event), which restores the scroll position
  // itself; navigate() (router.ts) dispatches its own event. Capture: runs before the router's.
  const byBrowser = useRef(false);
  useEffect(() => {
    const onPop = (event: Event): void => {
      byBrowser.current = event.isTrusted;
    };
    window.addEventListener("popstate", onPop, true);
    return () => window.removeEventListener("popstate", onPop, true);
  }, []);

  // A new screen replaced the old one, and with it the control that had the focus.
  const path = pathFor(route);
  const shownPath = useRef(path);
  useEffect(() => {
    if (shownPath.current === path) return;
    shownPath.current = path;
    if (!byBrowser.current) document.documentElement.scrollTop = 0;
    main.current?.focus({ preventScroll: true });
  }, [path]);

  // What had the focus in the page went away by itself, such as the link to an assessment that has
  // just ended: go on from the main region, not from the top of the document. Runs after the pages'
  // own effects, which may know better. React reports no blur for an element that it takes away.
  const focused = useRef<Element | null>(null);
  useEffect(() => {
    if (focused.current === null || focused.current.isConnected) return;
    focused.current = null;
    if (document.activeElement === document.body) main.current?.focus({ preventScroll: true });
  });

  // A file dropped anywhere but the drop zone would make the browser open it: the app would be
  // left, and the session, which is in memory only, lost. Dragged text still drops as usual.
  useEffect(() => {
    const keepPage = (event: DragEvent): void => {
      if (carriesFiles(event.dataTransfer)) event.preventDefault();
    };
    window.addEventListener("dragover", keepPage);
    window.addEventListener("drop", keepPage);
    return () => {
      window.removeEventListener("dragover", keepPage);
      window.removeEventListener("drop", keepPage);
    };
  }, []);

  const account = <Account email={email} onSignOut={onSignOut} />;
  return (
    <div className="app-shell" data-theme={theme} data-drawer={open ? "open" : "closed"}>
      <a className="skip-link" href="#main" inert={open}>
        Skip to content
      </a>
      <header className="app-topbar" inert={open}>
        <button
          ref={menuButton}
          type="button"
          className="lp-btn btn-ghost btn-icon"
          aria-label={compact && running.length > 0 ? "Navigation menu, assessment running" : "Navigation menu"}
          aria-controls="app-sidebar"
          aria-expanded={compact ? open : !collapsed}
          onClick={() => (compact ? setDrawer(true) : setCollapsed(!collapsed))}
        >
          <MenuIcon />
          {compact && running.length > 0 && <span className="menu-running" aria-hidden="true" />}
        </button>
        <BrandLogo />
        <ThemeToggle theme={theme} onToggle={toggleTheme} className="lp-btn btn-ghost btn-icon" />
        {!compact && account}
      </header>

      <div className="app-body">
        {open && <div className="app-scrim" onClick={() => setDrawer(false)} />}
        <div
          id="app-sidebar"
          className={rail ? "app-sidebar app-sidebar-rail" : "app-sidebar"}
          role={open ? "dialog" : undefined}
          aria-modal={open ? true : undefined}
          aria-label={open ? "Navigation menu" : undefined}
          inert={compact && !open}
        >
          {compact && (
            <div className="app-drawer-head">
              <BrandLogo />
              <button
                ref={closeButton}
                type="button"
                className="lp-btn btn-ghost btn-icon"
                aria-label="Close menu"
                onClick={() => setDrawer(false)}
              >
                <CloseIcon />
              </button>
            </div>
          )}
          <MainNav
            route={route}
            assessmentOption={assessmentOption}
            rail={rail}
            running={running}
            onWiden={() => setCollapsed(false)}
            onFollow={() => setDrawer(false)}
          />
          {compact && account}
        </div>

        <main
          id="main"
          ref={main}
          tabIndex={-1}
          inert={open}
          onFocus={(event) => (focused.current = event.target)}
          onBlur={(event) => {
            // Still the active element: only the window lost the focus.
            if (document.activeElement !== event.target) focused.current = null;
          }}
        >
          <ShellNotices
            notices={shownNotices}
            onOpen={(event, assessmentId) => {
              if (!isPlainClick(event)) return;
              event.preventDefault();
              navigate({ name: "assessment", assessmentId }); // which also takes the notice away
            }}
            onDismiss={(notice) => {
              onNoticeDone(notice.key);
              // The button that had the focus is gone.
              main.current?.focus({ preventScroll: true });
            }}
          />
          <div className="app-content">{children}</div>
        </main>
      </div>
    </div>
  );
}
