import { versionedDataUrl, type IndustryState, type MacroBenchmark, type MacroFactor } from "./research";

export interface PublishedDocument {
  id: string;
  kind: "industry" | "macro";
  type: "report" | "reference";
  topic: string;
  title: string;
  summary: string;
  path: string;
  sourcePath: string;
  publishedOn: string;
  revision: number;
  version: string;
  informationCutoff: string | null;
  markets: string[];
  regions: string[];
  regionId: "cn" | null;
  status: "published" | "withdrawn";
  withdrawalReason: string | null;
  indicatorPath: string | null;
  industryState?: IndustryState | null;
  macroState?: { asOf: string; regimeSummary?: string; factors?: MacroFactor[]; benchmarks?: MacroBenchmark[] } | null;
}

export interface PublicationDirectory {
  documents: PublishedDocument[];
  companyReportPaths: string[];
  industryCatalog?: {
    schemaVersion: 1;
    groups: { id: string; label: string }[];
    topics: { id: string; label: string; group: string; scope: string }[];
  } | null;
}

let cachedDirectory: Promise<PublicationDirectory> | null = null;

export async function loadPublicationDirectory(signal?: AbortSignal): Promise<PublicationDirectory> {
  if (!cachedDirectory) {
    cachedDirectory = (async () => {
      const response = await fetch(versionedDataUrl("/data/documents.json"));
      if (!response.ok) throw new Error("研究目录暂时无法读取");
      const data = await response.json();
      if (data.schemaVersion !== 1 || !Array.isArray(data.documents)) throw new Error("研究目录格式不正确");
      return {
        documents: data.documents,
        companyReportPaths: Array.isArray(data.companyReportPaths) ? data.companyReportPaths : [],
        industryCatalog: data.industryCatalog ?? null,
      };
    })().catch((error) => {
      cachedDirectory = null;
      throw error;
    });
  }
  if (!signal) return cachedDirectory;
  if (signal.aborted) throw new DOMException("Aborted", "AbortError");
  return new Promise<PublicationDirectory>((resolve, reject) => {
    const onAbort = () => reject(new DOMException("Aborted", "AbortError"));
    signal.addEventListener("abort", onAbort, { once: true });
    cachedDirectory!.then(
      (value) => { signal.removeEventListener("abort", onAbort); resolve(value); },
      (error) => { signal.removeEventListener("abort", onAbort); reject(error); },
    );
  });
}
