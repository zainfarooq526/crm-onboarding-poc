async function request(path, options = {}) {
  const res = await fetch(`/api${path}`, options);
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw new Error(body?.error || `Request failed (${res.status})`);
  return body;
}

const json = (method, data) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
});

export const api = {
  health: () => request("/health"),
  crms: () => request("/crm"),
  fields: (crm) => request(`/crm/${crm}/fields`),
  listImports: () => request("/imports"),
  getImport: (id) => request(`/imports/${id}`),
  upload: (file, target) => {
    const form = new FormData();
    form.append("file", file);
    form.append("target", target);
    return request("/imports", { method: "POST", body: form });
  },
  uploadSample: (target) => request(`/imports/sample?target=${target}`, { method: "POST" }),
  saveMapping: (id, mapping) => request(`/imports/${id}/mapping`, json("PUT", { mapping })),
  records: (id, status, page = 1, pageSize = 50) =>
    request(`/imports/${id}/records?page=${page}&page_size=${pageSize}${status ? `&status=${status}` : ""}`),
  sync: (id) => request(`/imports/${id}/sync`, { method: "POST" }),
  errorsCsvUrl: (id) => `/api/imports/${id}/errors.csv`,
  qualityReport: () => request("/quality-report?source=salesforce&target=hubspot"),
  qualityCsvUrl: (section) => `/api/quality-report/${section}.csv?source=salesforce&target=hubspot`,
  loadDemoData: () => request("/quality-report/demo-data", { method: "POST" }),
};
