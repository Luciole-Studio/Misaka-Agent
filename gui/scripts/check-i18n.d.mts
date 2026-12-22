export type I18nCategory = 'covered' | 'needs-translation' | 'non-ui' | 'manual-review'

export interface I18nCandidate {
  id: string
  file: string
  line: number
  column: number
  text: string
  raw: string
  kind: string
  context: string
  category: I18nCategory
  reason: string
  blocking: boolean
  allowlisted: boolean
}

export interface I18nReport {
  schemaVersion: number
  root: string
  dictionary: { file: string; keys: number }
  allowlist: string
  summary: {
    scannedFiles: number
    excludedFiles: number
    candidates: number
    uniqueText: number
    blocking: number
    byCategory: Record<I18nCategory, number>
    byKind: Record<string, number>
  }
  exclusions: Array<{ file: string; reason: string }>
  unusedAllowlist: Array<{ file: string; text: string; reason: string; category: 'non-ui' | 'manual-review' }>
  byFile: Record<
    string,
    { total: number; covered: number; 'needs-translation': number; 'non-ui': number; 'manual-review': number }
  >
  candidates: I18nCandidate[]
}

export interface BuildReportOptions {
  root: string
  dictionary: string
  allowlist: string
  cwd?: string
}

export function readDictionary(path: string, cwd?: string): { file: string; keys: string[] }
export function loadAllowlist(
  path: string,
  cwd?: string,
): {
  file: string
  entries: Array<{ file: string; text: string; reason: string; category: 'non-ui' | 'manual-review' }>
  used: Set<string>
}
export function buildReport(options: BuildReportOptions): I18nReport
export function renderMarkdown(report: I18nReport): string
export function writeReports(report: I18nReport, path: string): { jsonPath: string; markdownPath: string }
export function main(argv?: string[], cwd?: string): number
