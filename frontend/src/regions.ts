/**
 * The AWS Regions an assessment can be priced for: the commercial ones with a price snapshot in the
 * backend, which checks the choice against its own list. A backend test
 * (backend/tests/test_pricing_source.py) keeps the codes and names equal to
 * backend/src/migrateiq/core/regions.py and to the snapshot files.
 */

export interface Region {
  readonly code: string;
  readonly name: string;
}

export const REGION_GROUPS: ReadonlyArray<{ readonly label: string; readonly regions: readonly Region[] }> = [
  {
    label: "Africa",
    regions: [{ code: "af-south-1", name: "Africa (Cape Town)" }],
  },
  {
    label: "Asia Pacific",
    regions: [
      { code: "ap-south-2", name: "Asia Pacific (Hyderabad)" },
      { code: "ap-east-1", name: "Asia Pacific (Hong Kong)" },
      { code: "ap-southeast-3", name: "Asia Pacific (Jakarta)" },
      { code: "ap-southeast-5", name: "Asia Pacific (Malaysia)" },
      { code: "ap-southeast-4", name: "Asia Pacific (Melbourne)" },
      { code: "ap-south-1", name: "Asia Pacific (Mumbai)" },
      { code: "ap-southeast-6", name: "Asia Pacific (New Zealand)" },
      { code: "ap-northeast-3", name: "Asia Pacific (Osaka)" },
      { code: "ap-northeast-2", name: "Asia Pacific (Seoul)" },
      { code: "ap-southeast-1", name: "Asia Pacific (Singapore)" },
      { code: "ap-southeast-2", name: "Asia Pacific (Sydney)" },
      { code: "ap-east-2", name: "Asia Pacific (Taipei)" },
      { code: "ap-southeast-7", name: "Asia Pacific (Thailand)" },
      { code: "ap-northeast-1", name: "Asia Pacific (Tokyo)" },
    ],
  },
  {
    label: "Europe",
    regions: [
      { code: "eu-central-1", name: "Europe (Frankfurt)" },
      { code: "eu-west-1", name: "Europe (Ireland)" },
      { code: "eu-west-2", name: "Europe (London)" },
      { code: "eu-south-1", name: "Europe (Milan)" },
      { code: "eu-west-3", name: "Europe (Paris)" },
      { code: "eu-south-2", name: "Europe (Spain)" },
      { code: "eu-north-1", name: "Europe (Stockholm)" },
      { code: "eu-central-2", name: "Europe (Zurich)" },
    ],
  },
  {
    label: "Middle East",
    regions: [
      { code: "il-central-1", name: "Israel (Tel Aviv)" },
      { code: "me-south-1", name: "Middle East (Bahrain)" },
      { code: "me-central-1", name: "Middle East (UAE)" },
    ],
  },
  {
    label: "North America",
    regions: [
      { code: "ca-central-1", name: "Canada (Central)" },
      { code: "ca-west-1", name: "Canada West (Calgary)" },
      { code: "mx-central-1", name: "Mexico (Central)" },
      { code: "us-east-1", name: "US East (N. Virginia)" },
      { code: "us-east-2", name: "US East (Ohio)" },
      { code: "us-west-1", name: "US West (N. California)" },
      { code: "us-west-2", name: "US West (Oregon)" },
    ],
  },
  {
    label: "South America",
    regions: [
      { code: "sa-west-1", name: "South America (Chile)" },
      { code: "sa-east-1", name: "South America (Sao Paulo)" },
    ],
  },
];

const NAMES: ReadonlyMap<string, string> = new Map(
  REGION_GROUPS.flatMap((group) => group.regions.map(({ code, name }) => [code, name])),
);

/** What a dropdown value must be before it is sent: "" (nothing chosen) is not a Region. */
export function isRegionCode(value: string): boolean {
  return NAMES.has(value);
}

/** "Asia Pacific (Mumbai), ap-south-1", or the code alone for a Region that is not in the list. */
export function regionText(code: string): string {
  const name = NAMES.get(code);
  return name === undefined ? code : `${name}, ${code}`;
}
