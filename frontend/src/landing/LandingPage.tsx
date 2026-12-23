/**
 * Public landing page for signed-out visitors, styled after the CloudThat brand (tokens.css).
 * Static content only: no data, no network, no external assets. Every call to action starts the
 * existing managed login flow through the `onSignIn` / `onSignUp` callbacks the App passes in;
 * this component never talks to auth.
 *
 * CSP (infra/modules/web/security_headers.json): script-src and style-src 'self', so all styling
 * is in landing.css / tokens.css (no style attributes) and icons are inline SVG components.
 */

import type { ReactNode } from "react";
import { ErrorNotice } from "../components/ErrorNotice";
import { BrandLogo } from "./BrandLogo";
import {
  ArrowRightIcon,
  CheckIcon,
  ChevronIcon,
  CoinIcon,
  DownloadIcon,
  GaugeIcon,
  KeyIcon,
  LockIcon,
  ReportIcon,
  ScaleIcon,
  ScanIcon,
  ServerIcon,
  SheetIcon,
  ShieldIcon,
  StorageIcon,
  TrashIcon,
  UploadIcon,
  UsersIcon,
} from "./icons";
import { useTheme } from "./theme";
import { ThemeToggle } from "./ThemeToggle";
import "./fonts";
import "./tokens.css";
import "./landing.css";

export interface LandingPageProps {
  readonly onSignIn: () => void;
  /** Opens the managed login sign-up page. */
  readonly onSignUp: () => void;
  /** False hides Signup and Sign up; Get Started then opens sign-in. */
  readonly selfSignUpEnabled: boolean;
  readonly error: unknown;
}

const NAV_LINKS: ReadonlyArray<readonly [string, string]> = [
  ["#capabilities", "Capabilities"],
  ["#how-it-works", "How it works"],
  ["#security", "Security"],
  ["#faq", "FAQ"],
];

const CAPABILITIES: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "RVTools and CSV import",
    text: "Upload the RVTools .xlsx export of your VMware estate, or a CSV with one row per server.",
    icon: <SheetIcon />,
  },
  {
    title: "EC2 instance sizing",
    text: "Each server is matched to the cheapest current-generation instance type, where one fits. RVTools exports are sized on allocated vCPU and memory; right-sizing on utilisation needs a CSV with CPU and memory utilisation figures.",
    icon: <ServerIcon />,
  },
  {
    title: "EBS gp3 storage sizing",
    text: "Provisioned disk capacity is carried across and priced as EBS gp3 storage, per server.",
    icon: <StorageIcon />,
  },
  {
    title: "AWS Price List pricing",
    text: "The estimate is monthly On-Demand cost from AWS Price List rates for the AWS Region you choose. A 1-year Savings Plan figure is shown only when rates are available for every server.",
    icon: <CoinIcon />,
  },
  {
    title: "TCO against current cost",
    text: "Enter what you pay each month today and see the monthly and annual difference on AWS.",
    icon: <ScaleIcon />,
  },
  {
    title: "PDF and CSV reports",
    text: "A presentable PDF for stakeholders and a CSV for your own analysis, with spreadsheet-safe cells.",
    icon: <DownloadIcon />,
  },
  {
    title: "Tenant isolation and MFA",
    text: "Each account's data is kept separate, and every account signs in with multi-factor authentication.",
    icon: <UsersIcon />,
  },
  {
    title: "Malware-scanned uploads",
    text: "Files are scanned for malware and processed only once the scan is clean; they are encrypted and never executed.",
    icon: <ScanIcon />,
  },
];

const STEPS: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "Upload your inventory",
    text: "Export your VMware estate with RVTools and upload the .xlsx file, or upload a CSV of your servers. The file is malware-scanned before anything reads it.",
    icon: <UploadIcon />,
  },
  {
    title: "We size and price it",
    text: "Each server is matched to an EC2 instance type where one fits, then priced with its EBS storage at AWS Price List rates for the AWS Region you choose. RVTools servers are sized on allocated capacity; add utilisation in a CSV to right-size.",
    icon: <GaugeIcon />,
  },
  {
    title: "Download your report",
    text: "Review the results in the browser, then download the assessment as a PDF to share and a CSV to work with.",
    icon: <ReportIcon />,
  },
];

const REPORT_FIELDS: ReadonlyArray<readonly [string, string]> = [
  ["Server", "Name, operating system, vCPU and memory from your inventory; the CSV report adds storage"],
  ["Recommendation", "An EC2 instance type where one fits; the CSV report adds its category and architecture"],
  ["Sizing basis", "In the CSV report: required vCPU and memory, and whether allocated capacity was used"],
  ["Confidence and assumptions", "A confidence level per server, and the assumptions behind the estimate with their reasons"],
  ["Cost per server", "Monthly On-Demand compute and EBS storage; a 1-year Savings Plan figure only when rates exist for every server"],
  ["TCO summary", "Current monthly cost against AWS On-Demand, with the monthly and annual difference"],
  ["Left out of the total", "Powered-off and suspended VMs with what each would cost, servers that could not be sized, and licences not in the price"],
];

const SECURITY: ReadonlyArray<{ title: string; text: string; icon: ReactNode }> = [
  {
    title: "Strict tenant isolation",
    text: "Each account's data is kept separate. Your tenant is taken from your verified sign-in, never from what the browser sends.",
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
    text: "Delete an assessment when you no longer need it. Its uploaded file and reports are removed within a day.",
    icon: <TrashIcon />,
  },
];

const FAQ: ReadonlyArray<{ q: string; a: ReactNode }> = [
  {
    q: "Which file formats can I upload?",
    a: (
      <p>
        An RVTools export in .xlsx format, or a CSV file with one row per server, up to 5,000
        servers. Files up to 10&nbsp;MiB (.xlsx) or 5&nbsp;MiB (CSV) are accepted. A file that
        contains any formula or macro is rejected as a whole. For an existing AWS account, it is the
        .json file that our read-only script writes, up to 10&nbsp;MiB.
      </p>
    ),
  },
  {
    q: "Which source environments and AWS Region are covered?",
    a: (
      <p>
        The pilot covers on-premises and VMware servers moving to AWS. You choose the AWS Region
        when you start such an assessment, from the commercial AWS Regions; GovCloud and the China
        Regions are not covered. Prices come from the AWS Price List. For an existing AWS account,
        MigrateIQ shows what is in it and what it costs.
      </p>
    ),
  },
  {
    q: "Are software licences included?",
    a: (
      <p>
        Windows Server is priced with its licence included. Other commercial licences, such as
        SQL Server, Oracle and the Red Hat or SUSE premium, are not included in the price: they are
        treated as bring your own licence (BYOL). The report flags servers where it detects this:
        Red Hat and SUSE from the operating system, Oracle Database from the VM name, and SQL Server
        from either.
      </p>
    ),
  },
  {
    q: "What happens to powered-off VMs?",
    a: (
      <p>
        Powered-off and suspended VMs that an RVTools export marks as such are left out of the total
        and listed separately, with what each would cost per month if migrated. A CSV carries no
        power state, so every row counts as running: remove the rows of servers that are not moving.
      </p>
    ),
  },
  {
    q: "Is a Savings Plan price shown?",
    a: (
      <p>
        The estimate is On-Demand. A 1-year Savings Plan figure is shown only when rates are
        available for every server in the assessment; otherwise it reads &ldquo;Not available&rdquo;.
      </p>
    ),
  },
  {
    q: "Can I remove my data?",
    a: (
      <p>
        Yes. You can delete any of your assessments once it has finished processing; its uploaded
        file and reports are removed within a day.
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
    ["app-server-01", "4 vCPU · 16 GiB", "m5a.xlarge"],
    ["db-server-02", "8 vCPU · 64 GiB", "r5a.2xlarge"],
    ["dev-web-03", "2 vCPU · 4 GiB", "t3.medium"],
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

export function LandingPage({ onSignIn, onSignUp, selfSignUpEnabled, error }: LandingPageProps) {
  const onGetStarted = selfSignUpEnabled ? onSignUp : onSignIn;
  const [theme, toggleTheme] = useTheme();
  const hasError = error !== null && error !== undefined;
  return (
    <div className="landing" data-theme={theme}>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="lp-nav">
        <div className="lp-container lp-nav-inner">
          <BrandLogo />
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
            <button type="button" className="lp-btn lp-btn-primary" onClick={onSignIn}>
              Login
            </button>
            {selfSignUpEnabled && (
              <button type="button" className="lp-btn lp-btn-signup" onClick={onSignUp}>
                Signup
              </button>
            )}
            <ThemeToggle theme={theme} onToggle={toggleTheme} />
          </div>
        </div>
      </header>

      <main id="main" tabIndex={-1}>
        <nav aria-label="On this page" className="lp-mobile-sections">
          <ul className="lp-container">
            {NAV_LINKS.map(([href, label]) => (
              <li key={href}>
                <a href={href}>{label}</a>
              </li>
            ))}
          </ul>
        </nav>
        {hasError && (
          <div className="lp-container lp-alert">
            <ErrorNotice error={error} />
          </div>
        )}

        <section className="lp-hero" aria-labelledby="hero-title">
          <div className="lp-container lp-hero-inner">
            <p className="lp-eyebrow">AWS migration assessment</p>
            <h1 id="hero-title" className="lp-display">
              MigrateIQ
            </h1>
            <p className="lp-hero-tagline">
              Turn your server inventory into a sized and priced AWS migration plan.
            </p>
            <p className="lp-hero-sub">
              Upload an RVTools export or a CSV of your on-premises or VMware servers. MigrateIQ
              recommends an EC2 instance type for each server where one fits, prices it with its EBS
              storage from the AWS Price List for the AWS Region you choose, compares the total with
              what you pay today, and gives you the assessment as a PDF and a CSV.
            </p>
            <div className="lp-cta-row lp-cta-center">
              <button type="button" className="lp-btn lp-btn-primary lp-btn-lg" onClick={onGetStarted}>
                Get Started
                <ArrowRightIcon className="icon icon-sm" />
              </button>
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
            <ResultsPreview />
          </div>
        </section>

        <section id="capabilities" className="lp-section" aria-labelledby="capabilities-title">
          <div className="lp-container">
            <SectionHeading
              id="capabilities-title"
              eyebrow="Our capabilities"
              title="Everything you need for a first migration estimate"
              lead="Sizing, pricing and a total cost comparison, worked out per server from the inventory you already have."
            />
            <ul className="lp-grid lp-grid-2">
              {CAPABILITIES.map((item) => (
                <li key={item.title} className="lp-card lp-capability">
                  <span className="lp-icon-tile">{item.icon}</span>
                  <div>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="lp-band" aria-labelledby="band-title">
          <div className="lp-container lp-band-inner">
            <div className="lp-band-copy">
              <h2 id="band-title" className="visually-hidden">
                Inventory plus AWS cost
              </h2>
              <p>
                MigrateIQ reads the server inventory you already have, sizes your servers for Amazon
                EC2 and EBS, and prices the result with the AWS Price List, so you can compare a move
                to AWS with what you spend today before you plan the migration.
              </p>
            </div>
            <p className="lp-band-words" aria-hidden="true">
              <span>Inventory</span>
              <span>+</span>
              <span>AWS Cost</span>
            </p>
          </div>
        </section>

        <section id="how-it-works" className="lp-section lp-section-alt" aria-labelledby="how-title">
          <div className="lp-container">
            <SectionHeading
              id="how-title"
              eyebrow="How it works"
              title="From inventory to assessment in three steps"
            />
            <ol className="lp-grid lp-grid-3">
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

        <section id="what-you-get" className="lp-section" aria-labelledby="get-title">
          <div className="lp-container lp-split">
            <SectionHeading
              id="get-title"
              eyebrow="What you get"
              title="A report you can hand to finance and engineering"
              lead="Every figure is traceable to a server in your inventory, and the assumptions behind the estimate are written down."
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
            <ul className="lp-grid lp-grid-3">
              {SECURITY.map((item) => (
                <li key={item.title} className="lp-card lp-capability">
                  <span className="lp-icon-tile">{item.icon}</span>
                  <div>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </div>
                </li>
              ))}
            </ul>
            <p className="lp-security-note">
              <ShieldIcon className="icon icon-sm" />
              Uploaded files are never executed; only the values in them are read.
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
            <p>
              {selfSignUpEnabled ? "Create an account" : "Sign in"}, upload your inventory and get your
              first assessment.
            </p>
            <div className="lp-cta-row lp-cta-center">
              <button type="button" className="lp-btn lp-btn-on-band lp-btn-lg" onClick={onGetStarted}>
                Get Started
                <ArrowRightIcon className="icon icon-sm" />
              </button>
              <button type="button" className="lp-btn lp-btn-outline-on-band lp-btn-lg" onClick={onSignIn}>
                Login
              </button>
            </div>
          </div>
        </section>
      </main>

      <footer className="lp-footer">
        <div className="lp-container lp-footer-inner">
          <div className="lp-footer-brand">
            <BrandLogo variant="footer" />
            <p>by CloudThat</p>
            <p className="lp-footer-line">
              Sized and priced AWS migration assessments from your server inventory.
            </p>
          </div>
          <nav aria-label="Account" className="lp-footer-links">
            <ul>
              <li>
                <button type="button" className="lp-link-button" onClick={onSignIn}>
                  Sign in
                </button>
              </li>
              {selfSignUpEnabled && (
                <li>
                  <button type="button" className="lp-link-button" onClick={onSignUp}>
                    Sign up
                  </button>
                </li>
              )}
            </ul>
          </nav>
          <p className="lp-footer-small">
            © 2026 CloudThat Technologies. AWS, Amazon EC2 and Amazon EBS are trademarks of
            Amazon.com, Inc. or its affiliates.
          </p>
        </div>
      </footer>
    </div>
  );
}
