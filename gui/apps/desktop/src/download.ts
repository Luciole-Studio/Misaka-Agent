export function allowedDownloadName(name: string): boolean {
  return /^[^<>:"/\\|?*\x00-\x1f]+\.(md|txt|json|zip|pdf|docx|ris)$/i.test(name);
}
