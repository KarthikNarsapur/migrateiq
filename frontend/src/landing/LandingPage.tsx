/**
 * Public landing page for signed-out visitors. Static content only: no data, no network, no
 * external assets. Both calls to action start the existing managed login flow through the
 * `onSignIn` / `onGetStarted` callbacks the App passes in; this component never talks to auth.
 *
 * CSP (infra/modules/web/security_headers.json): script-src and style-src 'self', so all styling
 * is in landing.css / tokens.css (no style attributes) and icons are inline SVG components.
 */

import type { ReactNode } from "react";
import { ErrorNotice } from "../components/ErrorNotice";
import {
  ArrowRightIcon,
  CheckIcon,
  ChevronIcon,
  CoinIcon,
  DownloadIcon,
  GaugeIcon,
  KeyIcon,
  LockIcon,
  LogoMark,
  ReportIcon,
  ScaleIcon,
  ScanIcon,
  ServerIcon,
  ShieldIcon,
  StorageIcon,
  TagIcon,
  TrashIcon,
  UploadIcon,
  UsersIcon,
} from "./icons";
import "./tokens.css";
import "./landing.css";

export interface LandingPageProps {
  readonly onSignIn: () => void;
  readonly onGetStarted: () => void;
  readonly error: unknown;
}

const NAV_LINKS: ReadonlyArray<readonly [string, string]> = [
  ["#how-it-works", "How it works"],
  ["#features", "Features"],
  ["#security", "Security"],
  ["#faq", "FAQ"],
];

const STEPS: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "Upload your inventory",
    text: "Export your VMware estate with RVTools and upload the .xlsx file, or upload a CSV of your servers. The file is malware-scanned before anything reads it.",
    icon: <UploadIcon />,
  },
  {
    title: "We size and price it",
    text: "Each server is matched to a right-sized EC2 instance type and EBS storage, then priced with AWS Price List rates for ap-south-1 (Mumbai).",
    icon: <GaugeIcon />,
  },
  {
    title: "Download your report",
    text: "Review the results in the browser, then download the assessment as a PDF to share and a CSV to work with.",
    icon: <ReportIcon />,
  },
];

const FEATURES: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "Right-sized EC2 instances",
    text: "A recommended instance type for every server, sized from its vCPU and memory, using utilisation where your export includes it.",
    icon: <ServerIcon />,
  },
  {
    title: "EBS storage per server",
    text: "Provisioned disk capacity carried across to EBS, priced alongside compute.",
    icon: <StorageIcon />,
  },
  {
    title: "Monthly On-Demand cost",
    text: "A per-server and total monthly On-Demand figure from published AWS prices.",
    icon: <CoinIcon />,
  },
  {
    title: "1-year Savings Plan view",
    text: "A 1-year Savings Plan monthly figure where a rate is available, shown next to On-Demand.",
    icon: <TagIcon />,
  },
  {
    title: "TCO against today",
    text: "Enter what you spend each month today and see the monthly and annual difference on AWS.",
    icon: <ScaleIcon />,
  },
  {
    title: "PDF and CSV export",
    text: "A presentable PDF for stakeholders and a CSV for your own analysis, with spreadsheet-safe cells.",
    icon: <DownloadIcon />,
  },
];

const REPORT_FIELDS: ReadonlyArray<readonly [string, string]> = [
  ["Server", "Name, operating system, vCPU, memory and storage from your inventory"],
  ["Recommendation", "EC2 instance type, category and architecture"],
  ["Sizing basis", "Required vCPU and memory, and whether utilisation or allocated capacity was used"],
  ["Confidence and notes", "A confidence level and plain-language notes on every assumption made"],
  ["Cost per server", "Monthly On-Demand compute, EBS storage and, where available, 1-year Savings Plan"],
  ["TCO summary", "Current monthly cost against AWS, with monthly and annual savings"],
];

const SECURITY: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "Strict tenant isolation",
    text: "Every organisation's data is kept separate. Your tenant is taken from your verified sign-in, never from what the browser sends.",
    icon: <UsersIcon />,
  },
  {
    title: "Multi-factor authentication",
    text: "Every account signs in with a password and an authenticator app code.",
    icon: <KeyIcon />,
  },
  {
    title: "Malware-scanned uploads",
    text: "Uploaded files are scanned for malware and are only processed once the scan is clean.",
    icon: <ScanIcon />,
  },
  {
    title: "Encrypted files",
    text: "Uploads, results and reports are encrypted at rest and in transit.",
    icon: <LockIcon />,
  },
  {
    title: "You can delete your data",
    text: "Delete an assessment when you no longer need it. Its uploaded file and reports are removed with it.",
    icon: <TrashIcon />,
  },
];

const FAQ: ReadonlyArray<{ q: string; a: ReactNode }> = [
  {
    q: "Which file formats can I upload?",
    a: (
      <p>
        An RVTools export in .xlsx format, or a CSV file with one row per server. Files up to
        10&nbsp;MiB (.xlsx) or 5&nbsp;MiB (CSV) are accepted. Files with macros are rejected.
      </p>
    ),
  },
  {
    q: "Which source environments and AWS Region are covered?",
    a: (
      <p>
        The pilot covers on-premises and VMware servers moving to AWS, priced for the Asia Pacific
        (Mumbai) Region, ap-south-1. Prices come from the AWS Price List.
      </p>
    ),
  },
  {
    q: "Are software licences included?",
    a: (
      <p>
        No. Commercial licences such as SQL Server and the Red Hat or SUSE premium are not included
        in the price: they are treated as bring your own licence (BYOL), and the report notes every
        server where this applies.
      </p>
    ),
  },
  {
    q: "What happens to powered-off VMs?",
    a: (
      <p>
        Powered-off VMs are listed separately, so you can decide whether they move, rather than
        being silently added to your running cost.
      </p>
    ),
  },
  {
    q: "Is a Savings Plan price always shown?",
    a: (
      <p>
        Only where a rate is available. When it is not, the report says so instead of showing an
        estimate.
      </p>
    ),
  },
  {
    q: "Can I remove my data?",
    a: (
      <p>
        Yes. You can delete any of your assessments once it has finished processing; its uploaded
        file and reports are removed with it.
      </p>
    ),
  },
];

function SectionHeading({
  id,
  eyebrow,
  title,
  lead,
}: {
  readonly id: string;
  readonly eyebrow: string;
  readonly title: string;
  readonly lead?: string;
}) {
  return (
    <div className="lp-section-head">
      <p className="lp-eyebrow">{eyebrow}</p>
      <h2 id={id}>{title}</h2>
      {lead !== undefined && <p className="lp-lead">{lead}</p>}
    </div>
  );
}

/** Product visual: an illustrative results card. No real or estimated prices are shown. */
function ResultsPreview() {
  const rows: ReadonlyArray<readonly [string, string, string]> = [
    ["app-server-01", "4 vCPU · 16 GiB", "m6i.xlarge"],
    ["db-server-02", "8 vCPU · 64 GiB", "r6i.2xlarge"],
    ["web-server-03", "2 vCPU · 4 GiB", "t3.medium"],
  ];
  return (
    <figure className="lp-preview" aria-labelledby="lp-preview-caption">
      <div className="lp-preview-card">
        <div className="lp-preview-bar">
          <span className="lp-preview-dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
          <span className="lp-preview-title">Assessment results</span>
          <span className="lp-badge lp-badge-success">
            <CheckIcon className="icon icon-sm" />
            Completed
          </span>
        </div>
        <div className="lp-preview-body">
          <dl className="lp-preview-stats">
            <div>
              <dt>Servers sized</dt>
              <dd>3 of 3</dd>
            </div>
            <div>
              <dt>Region</dt>
              <dd>ap-south-1</dd>
            </div>
            <div>
              <dt>Pricing</dt>
              <dd>AWS Price List</dd>
            </div>
          </dl>
          <table className="lp-preview-table">
            <caption className="visually-hidden">Example recommendations</caption>
            <thead>
              <tr>
                <th scope="col">Server</th>
                <th scope="col">Current</th>
                <th scope="col">Recommended</th>
                <th scope="col">Monthly</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([name, current, type]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{current}</td>
                  <td>
                    <span className="lp-chip">{type}</span>
                  </td>
                  <td>
                    <span className="lp-skeleton" aria-hidden="true" />
                    <span className="visually-hidden">From AWS Price List</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="lp-preview-tco" aria-hidden="true">
            <div className="lp-preview-tco-row">
              <span>Current</span>
              <span className="lp-meter lp-meter-current" />
            </div>
            <div className="lp-preview-tco-row">
              <span>AWS</span>
              <span className="lp-meter lp-meter-aws" />
            </div>
          </div>
          <div className="lp-preview-actions" aria-hidden="true">
            <span className="lp-preview-btn">PDF</span>
            <span className="lp-preview-btn">CSV</span>
          </div>
        </div>
      </div>
      <figcaption id="lp-preview-caption" className="lp-preview-caption">
        Illustrative layout. Your figures come from your own inventory and AWS Price List rates.
      </figcaption>
    </figure>
  );
}

export function LandingPage({ onSignIn, onGetStarted, error }: LandingPageProps) {
  const hasError = error !== null && error !== undefined;
  return (
    <div className="landing">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="lp-nav">
        <div className="lp-container lp-nav-inner">
          <span className="lp-brand">
            <LogoMark />
            <span className="lp-brand-name">MigrateIQ</span>
          </span>
          <nav aria-label="Page sections" className="lp-nav-links">
            <ul>
              {NAV_LINKS.map(([href, label]) => (
                <li key={href}>
                  <a href={href}>{label}</a>
                </li>
              ))}
            </ul>
          </nav>
          <div className="lp-nav-actions">
            <button type="button" className="lp-btn lp-btn-ghost" onClick={onSignIn}>
              Sign in
            </button>
            <button type="button" className="lp-btn lp-btn-primary" onClick={onGetStarted}>
              Get started
            </button>
          </div>
        </div>
      </header>

      <main id="main" tabIndex={-1}>
        {hasError && (
          <div className="lp-container lp-alert">
            <ErrorNotice error={error} />
          </div>
        )}

        <section className="lp-hero" aria-labelledby="hero-title">
          <div className="lp-container lp-hero-grid">
            <div className="lp-hero-copy">
              <p className="lp-pill">Pilot: on-premises and VMware to AWS (ap-south-1)</p>
              <h1 id="hero-title">
                Turn your server inventory into a right-sized <span className="lp-highlight">AWS</span>{" "}
                migration plan
              </h1>
              <p className="lp-hero-sub">
                Upload an RVTools export or a CSV. MigrateIQ recommends an EC2 instance type and EBS
                storage for every server, prices it with the AWS Price List and compares the total
                with what you pay today.
              </p>
              <div className="lp-cta-row">
                <button type="button" className="lp-btn lp-btn-primary lp-btn-lg" onClick={onGetStarted}>
                  Get started
                  <ArrowRightIcon className="icon icon-sm" />
                </button>
                <a className="lp-btn lp-btn-secondary lp-btn-lg" href="#how-it-works">
                  See how it works
                </a>
              </div>
              <ul className="lp-checks">
                <li>
                  <CheckIcon className="icon icon-sm" />
                  RVTools .xlsx or CSV
                </li>
                <li>
                  <CheckIcon className="icon icon-sm" />
                  PDF and CSV report
                </li>
                <li>
                  <CheckIcon className="icon icon-sm" />
                  MFA on every account
                </li>
              </ul>
            </div>
            <ResultsPreview />
          </div>
        </section>

        <section id="how-it-works" className="lp-section" aria-labelledby="how-title">
          <div className="lp-container">
            <SectionHeading
              id="how-title"
              eyebrow="How it works"
              title="From inventory to assessment in three steps"
            />
            <ol className="lp-steps">
              {STEPS.map((step, index) => (
                <li key={step.title} className="lp-card lp-step">
                  <span className="lp-step-number" aria-hidden="true">
                    {index + 1}
                  </span>
                  <span className="lp-icon-tile">{step.icon}</span>
                  <h3>
                    <span className="visually-hidden">Step {index + 1}: </span>
                    {step.title}
                  </h3>
                  <p>{step.text}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section id="features" className="lp-section lp-section-alt" aria-labelledby="features-title">
          <div className="lp-container">
            <SectionHeading
              id="features-title"
              eyebrow="Features"
              title="Everything you need for a first migration estimate"
              lead="Sizing, pricing and a total cost comparison, worked out per server from the inventory you already have."
            />
            <ul className="lp-grid lp-grid-3">
              {FEATURES.map((feature) => (
                <li key={feature.title} className="lp-card lp-feature">
                  <span className="lp-icon-tile">{feature.icon}</span>
                  <h3>{feature.title}</h3>
                  <p>{feature.text}</p>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section id="what-you-get" className="lp-section" aria-labelledby="get-title">
          <div className="lp-container lp-split">
            <SectionHeading
              id="get-title"
              eyebrow="What you get"
              title="A report you can hand to finance and engineering"
              lead="Every figure is traceable to a server in your inventory, and every assumption is written down next to it."
            />
            <dl className="lp-fields">
              {REPORT_FIELDS.map(([term, description]) => (
                <div key={term} className="lp-field">
                  <dt>
                    <CheckIcon className="icon icon-sm" />
                    {term}
                  </dt>
                  <dd>{description}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        <section id="security" className="lp-section lp-section-alt" aria-labelledby="security-title">
          <div className="lp-container">
            <SectionHeading
              id="security-title"
              eyebrow="Security"
              title="Built to keep your inventory data safe"
              lead="Server inventories describe your estate. MigrateIQ treats them that way."
            />
            <ul className="lp-grid lp-grid-security">
              {SECURITY.map((item) => (
                <li key={item.title} className="lp-card lp-security-item">
                  <span className="lp-icon-tile lp-icon-tile-accent">{item.icon}</span>
                  <div>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </div>
                </li>
              ))}
            </ul>
            <p className="lp-security-note">
              <ShieldIcon className="icon icon-sm" />
              Uploaded files are never executed; only their cell values are read.
            </p>
          </div>
        </section>

        <section id="faq" className="lp-section" aria-labelledby="faq-title">
          <div className="lp-container lp-faq-wrap">
            <SectionHeading id="faq-title" eyebrow="FAQ" title="Questions, answered" />
            <div className="lp-faq">
              {FAQ.map((item) => (
                <details key={item.q} className="lp-faq-item">
                  <summary>
                    <span>{item.q}</span>
                    <ChevronIcon className="icon lp-faq-chevron" />
                  </summary>
                  <div className="lp-faq-answer">{item.a}</div>
                </details>
              ))}
            </div>
          </div>
        </section>

        <section className="lp-final" aria-labelledby="final-title">
          <div className="lp-container lp-final-inner">
            <h2 id="final-title">Ready to size your estate for AWS?</h2>
            <p>Create an account, upload your inventory and get your first assessment.</p>
            <div className="lp-cta-row lp-cta-center">
              <button type="button" className="lp-btn lp-btn-accent lp-btn-lg" onClick={onGetStarted}>
                Get started
                <ArrowRightIcon className="icon icon-sm" />
              </button>
              <button type="button" className="lp-btn lp-btn-on-dark lp-btn-lg" onClick={onSignIn}>
                Sign in
              </button>
            </div>
          </div>
        </section>
      </main>

      <footer className="lp-footer">
        <div className="lp-container lp-footer-inner">
          <span className="lp-brand lp-brand-footer">
            <LogoMark />
            <span className="lp-brand-name">MigrateIQ</span>
          </span>
          <p>AWS migration assessments by CloudThat.</p>
          <p className="lp-footer-small">
            AWS, Amazon EC2 and Amazon EBS are trademarks of Amazon.com, Inc. or its affiliates.
          </p>
        </div>
      </footer>
    </div>
  );
}
