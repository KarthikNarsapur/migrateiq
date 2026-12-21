/**
 * Brand slot. Today it renders the text wordmark "MigrateIQ" only.
 *
 * The CloudThat logo must not be drawn, recreated or approximated (Brand Manual 2024: the logo is
 * never altered), and no licensed file is in the repository yet. When the official SVG is
 * supplied, add it under src/landing/ as a file (imported as a URL so it is served from 'self'),
 * render it here as <img src={logoUrl} alt="..."> and keep the wordmark text as the accessible
 * name. Do not inline a hand-made copy.
 */

export function BrandLogo({ variant = "header" }: { readonly variant?: "header" | "footer" }) {
  return (
    <span className={`lp-brand lp-brand-${variant}`}>
      <span className="lp-wordmark">MigrateIQ</span>
    </span>
  );
}
