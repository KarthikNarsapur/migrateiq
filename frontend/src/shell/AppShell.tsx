/**
 * The frame around every signed-in screen: top bar, sidebar menu and the main region.
 *
 * On wide screens the sidebar is always there and the menu button narrows it to icons. On small
 * screens the same element is a modal drawer: opening it moves the focus in and makes the rest of
 * the page inert; Escape, the scrim, the close button and navigation close it and give the focus
 * back. All of this state is in memory only.
 */

import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { BrandLogo } from "../landing/BrandLogo";
import { CloseIcon, MenuIcon, SignOutIcon } from "../landing/icons";
import { useTheme } from "../landing/theme";
import { ThemeToggle } from "../landing/ThemeToggle";
import { navigate, pathFor, type Route } from "../router";
import { carriesFiles } from "./fileDrag";
import { NAV_ITEMS, type NavItem } from "./navigation";
import { useCompact } from "./useCompact";
import "../landing/fonts";

export interface AppShellProps {
  readonly route: Route;
  /** Display only. */
  readonly email: string | null;
  readonly onSignOut: () => void;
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

export function AppShell({ route, email, onSignOut, children }: AppShellProps) {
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

  function follow(event: MouseEvent<HTMLAnchorElement>, item: NavItem): void {
    // Leave new-tab and new-window clicks to the browser.
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    setDrawer(false);
    if (pathFor(item.route) !== path) navigate(item.route);
  }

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
          aria-label="Navigation menu"
          aria-controls="app-sidebar"
          aria-expanded={compact ? open : !collapsed}
          onClick={() => (compact ? setDrawer(true) : setCollapsed(!collapsed))}
        >
          <MenuIcon />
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
          <nav aria-label="Main" className="app-nav">
            <ul>
              {NAV_ITEMS.map((item) => (
                <li key={item.id}>
                  <a
                    href={pathFor(item.route)}
                    className="app-nav-link"
                    aria-current={item.routes.includes(route.name) ? "page" : undefined}
                    title={rail ? item.label : undefined}
                    onClick={(event) => follow(event, item)}
                  >
                    {item.icon}
                    <span className={rail ? "visually-hidden" : undefined}>{item.label}</span>
                  </a>
                </li>
              ))}
            </ul>
          </nav>
          {compact && account}
        </div>

        <main id="main" ref={main} tabIndex={-1} inert={open}>
          <div className="app-content">{children}</div>
        </main>
      </div>
    </div>
  );
}
