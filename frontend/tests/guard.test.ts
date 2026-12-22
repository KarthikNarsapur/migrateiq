import { describe, expect, it } from "vitest";
import {
  AWS_INVENTORY_TYPES,
  CSV_TYPE,
  JSON_TYPE,
  MAX_CSV_BYTES,
  MAX_JSON_BYTES,
  MAX_XLSX_BYTES,
  XLSX_TYPE,
  checkFile,
  normaliseMonthlyCost,
  type FileLike,
} from "../src/upload/guard";

const ZIP = [0x50, 0x4b, 0x03, 0x04];
const TEXT = [0x56, 0x4d, 0x2c, 0x43]; // "VM,C"

function fakeFile(name: string, size: number, type: string, head: number[]): FileLike {
  return {
    name,
    size,
    type,
    slice: (start = 0, end = size) => ({
      arrayBuffer: async () => new Uint8Array(head.slice(start, Math.min(end, head.length))).buffer,
    }),
  };
}

describe("checkFile", () => {
  it("accepts an xlsx and a csv within their limits and fixes the content type", async () => {
    await expect(checkFile(fakeFile("RVTools.xlsx", MAX_XLSX_BYTES, "", ZIP))).resolves.toEqual({
      ok: true,
      contentType: XLSX_TYPE,
      fileName: "RVTools.xlsx",
    });
    await expect(checkFile(fakeFile("servers.CSV", MAX_CSV_BYTES, "application/vnd.ms-excel", TEXT))).resolves.toEqual({
      ok: true,
      contentType: CSV_TYPE,
      fileName: "servers.CSV",
    });
  });

  it.each([
    ["servers.csv", MAX_CSV_BYTES + 1, "text/csv", TEXT, "too_large"],
    ["rv.xlsx", MAX_XLSX_BYTES + 1, XLSX_TYPE, ZIP, "too_large"],
    ["rv.xlsx", 0, XLSX_TYPE, ZIP, "empty_file"],
    ["rv.xls", 100, "application/vnd.ms-excel", ZIP, "unsupported_type"],
    ["rv.xlsm", 100, "", ZIP, "unsupported_type"],
    ["rv.zip", 100, "application/zip", ZIP, "unsupported_type"],
    ["rv.xlsx", 100, "application/zip", ZIP, "unsupported_type"],
    ["servers.csv", 100, "text/html", TEXT, "unsupported_type"],
    [".csv", 100, "text/csv", TEXT, "unsupported_type"],
    ["rv.xlsx", 100, XLSX_TYPE, TEXT, "unsupported_type"],
    ["servers.csv", 100, "text/csv", ZIP, "unsupported_type"],
    ["=cmd.csv", 100, "text/csv", TEXT, "invalid_file_name"],
    ["@SUM.csv", 100, "text/csv", TEXT, "invalid_file_name"],
    ["a\u0000b.csv", 100, "text/csv", TEXT, "invalid_file_name"],
    ["a\u202eb.csv", 100, "text/csv", TEXT, "invalid_file_name"],
    [`${"a".repeat(252)}.csv`, 100, "text/csv", TEXT, "invalid_file_name"],
  ])("rejects %s (size %i, type %s)", async (name, size, type, head, reason) => {
    await expect(checkFile(fakeFile(name, size, type, head))).resolves.toEqual({ ok: false, reason });
  });
});

describe("checkFile for the file of the AWS script", () => {
  const JSON_HEAD = [0x7b, 0x22, 0x66, 0x6f]; // {"fo

  it.each(["", "application/json", "text/plain"])("accepts .json reported as '%s'", async (type) => {
    const file = fakeFile("migrateiq-aws-inventory.JSON", MAX_JSON_BYTES, type, JSON_HEAD);
    await expect(checkFile(file, AWS_INVENTORY_TYPES)).resolves.toEqual({
      ok: true,
      contentType: JSON_TYPE,
      fileName: "migrateiq-aws-inventory.JSON",
    });
  });

  it.each([
    ["a.json", MAX_JSON_BYTES + 1, JSON_TYPE, JSON_HEAD, "too_large"],
    ["a.json", 0, JSON_TYPE, [], "empty_file"],
    ["a.json", 100, "text/html", JSON_HEAD, "unsupported_type"],
    ["a.json", 100, JSON_TYPE, ZIP, "unsupported_type"],
    ["a.json", 100, JSON_TYPE, [0x5b, 0x5d], "unsupported_type"],
    ["a.json", 100, JSON_TYPE, [0xef, 0xbb, 0xbf, 0x7b], "unsupported_type"],
    [".json", 100, JSON_TYPE, JSON_HEAD, "unsupported_type"],
    ["migrateiq_collect.py", 100, "", TEXT, "unsupported_type"],
    ["servers.csv", 100, "text/csv", TEXT, "unsupported_type"],
    ["rv.xlsx", 100, XLSX_TYPE, ZIP, "unsupported_type"],
    ["=a.json", 100, JSON_TYPE, JSON_HEAD, "invalid_file_name"],
  ])("rejects %s (size %i, type %s)", async (name, size, type, head, reason) => {
    await expect(checkFile(fakeFile(name, size, type, head), AWS_INVENTORY_TYPES)).resolves.toEqual({ ok: false, reason });
  });

  it("is refused where a server list is expected", async () => {
    await expect(checkFile(fakeFile("a.json", 100, JSON_TYPE, JSON_HEAD))).resolves.toEqual({
      ok: false,
      reason: "unsupported_type",
    });
  });
});

describe("normaliseMonthlyCost", () => {
  it.each(["0", "12500", "12500.5", "12500.50", "100000000"])("accepts %s", (value) => {
    expect(normaliseMonthlyCost(value)).toBe(value);
  });

  it.each(["", "-1", "1e5", "1,000", "12.345", "100000000.01", "NaN", "Infinity", " ", "0x10"])(
    "rejects %s",
    (value) => {
      expect(normaliseMonthlyCost(value)).toBeNull();
    },
  );
});
