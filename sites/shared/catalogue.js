/**
 * Download a catalogue file from the site's `data/` directory.
 *
 * Large files are also published as `<name>.json.gz`, because the CDN sends files over 10 MB
 * uncompressed and compresses files over about 1 MB poorly. The page unpacks those itself.
 */
export async function fetchCatalogueJson(url) {
  const useGz = url.endsWith(".gz") && typeof DecompressionStream === "function";
  const res = await fetch(useGz ? url : url.replace(/\.gz$/, ""));
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  if (!useGz) return res.json();
  return new Response(res.body.pipeThrough(new DecompressionStream("gzip"))).json();
}
