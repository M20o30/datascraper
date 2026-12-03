import { Activity, Boxes, CalendarClock, Database, Gauge, Globe, Layers3, Play, ScanSearch, Settings2, SlidersHorizontal } from 'lucide-react'
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import './style.css'

const browserFields = new Set(["wait_for_selector", "browser_headless", "scroll_steps", "scroll_wait_ms", "browser_session"])

type Actor = { id: string; name: string; description: string; version: string; modes: string[]; sources: string[]; verification: string; origin: 'built_in' | 'custom'; requires_datascraper: string }
type Job = {
  id: string; actor_id: string; dataset_id: string; status: string; created_at: string
  started_at: string | null; finished_at: string | null; message: string | null; end_reason: string | null; metrics: Record<string, number>
  input: { max_records?: number }; elapsed_seconds: number; records_per_second: number; eta_seconds: number | null
}
type Dataset = { id: string; name: string; created_at: string; record_count: number }
type Entry = { id: number; created_at: string; level: string; message: string }
type Metrics = { actors: number; records: number; jobs: Record<string, number>; cpu_percent: number; memory_percent: number; disk_percent: number }
type Field = { title: string; type?: string; const?: string; enum?: string[]; default?: unknown; minimum?: number; maximum?: number; anyOf?: Field[]; items?: Field }
type Schema = { input: { properties: Record<string, Field>; required?: string[] } }
type Preset = { id: string; name: string; actor_id: string; dataset_name: string | null; input: Record<string, unknown> }
type Schedule = Preset & { interval_seconds: number; next_run: number; enabled: number; last_job_id: string | null }
type SettingsData = { storage_directory: string; worker_limit: number; upstream_proxy_configured: boolean } & Record<string, string | number | boolean>
type Page = 'Overview' | 'Actors' | 'Jobs' | 'Datasets' | 'Automation' | 'Settings'

const navigation = [
  { page: 'Overview', icon: Gauge }, { page: 'Actors', icon: Boxes },
  { page: 'Jobs', icon: Activity }, { page: 'Datasets', icon: Database },
  { page: 'Automation', icon: CalendarClock }, { page: 'Settings', icon: Settings2 },
] as const
const pageDescription: Record<Page, string> = {
  Overview: 'Monitor local collection activity and resource usage.',
  Actors: 'Choose an Actor for an authorized source. Find saved configurations and imported templates in Automation.',
  Jobs: 'Track collection, review diagnostics, and manage job state.',
  Datasets: 'Inspect stored records and download your collections.',
  Automation: 'Reuse saved configurations, share templates, and schedule runs.',
  Settings: 'Set resource limits for future collection jobs.',
}
const labels: Record<string, string> = {
  start_urls: 'Starting URLs', allowed_domains: 'Allowed domains', max_pages: 'Maximum pages',
  max_depth: 'Crawl depth', max_records: 'Maximum unique records', request_delay: 'Request delay (seconds)',
  concurrency: 'Page concurrency', mode: 'Execution mode', wait_for_selector: 'Wait for CSS selector',
  item_selector: 'Item CSS selector', field_selectors: 'Field selectors (JSON)',
  pagination_selector: 'Pagination CSS selector', fields: 'Fields to collect',
  product_fields: 'Product fields (JSON)', product_link_selector: 'Product detail link selector',
  adapter: 'Source adapter', categories: 'Product categories',
  secret_headers: 'Credential environment references (JSON)', query_parameters: 'Query parameters (JSON)',
  field_map: 'Field mapping (JSON)', next_url_path: 'Next URL path', page_parameter: 'Page number parameter',
  download_images: 'Download image files', max_image_bytes: 'Maximum image bytes',
  allow_mudah_image_cdn: 'Allow authorized Mudah image CDN',
  max_requests: 'Maximum crawl requests', browser_headless: 'Run browser headless',
  category_map: 'Category mapping (JSON)', redact_contact_details: 'Redact contact details',
  scroll_steps: 'Browser scroll steps', scroll_wait_ms: 'Wait after scrolling (ms)', browser_session: 'Authorized browser session name',
  collection_mode: 'Product collection mode', start_url_type: 'Starting page type',
  listing_item_selector: 'Listing card CSS selector', listing_fields: 'Listing card fields (JSON)',
  detail_match_selector: 'Detail page CSS marker', max_listing_requests: 'Maximum listing requests',
  max_detail_requests: 'Maximum detail requests', max_images_per_product: 'Maximum images per product',
  max_image_storage_mib: 'Image storage limit per job (MiB)', conditions: 'Product conditions',
  subcategories: 'Product subcategories', location_contains: 'Location contains',
  min_price: 'Minimum advertised price', max_price: 'Maximum advertised price', price_currency: 'Price currency',
  result_link_selector: 'Search result link selector', result_next_selector: 'Search pagination selector',
  result_domains: 'Result domains', url_contains: 'Result URL contains', url_excludes: 'Exclude URL fragments',
}
const counter = new Intl.NumberFormat()
const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })

function duration(value: number) {
  const seconds = Math.ceil(value)
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ${minutes % 60}m`
  return `${Math.floor(hours / 24)}d ${hours % 24}h`
}

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, options)
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const error = body?.detail
    throw new Error(typeof error === 'string' ? error : Array.isArray(error) ? error.map((item) => item.msg ?? item).join(' · ') : `Request failed (${response.status})`)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

function change<T>(path: string, method: 'POST' | 'PATCH' | 'PUT' | 'DELETE', data?: unknown) {
  return api<T>(path, data === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  })
}

function useData<T>(path: string | null, interval = 0) {
  const [state, setState] = useState<{ path: string; value: T | null; error: string }>({ path: '', value: null, error: '' })
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      try {
        const value = await api<T>(path!, { signal: controller.signal })
        if (!controller.signal.aborted) setState({ path: path!, value, error: '' })
      } catch (error) {
        if (!controller.signal.aborted) setState({ path: path!, value: null, error: (error as Error).message })
      } finally {
        if (interval && !controller.signal.aborted) timer = setTimeout(load, interval)
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [path, interval])
  return state.path === path ? state : { value: null, error: '' }
}

function Empty({ children }: { children: ReactNode }) { return <div className="empty">{children}</div> }
function ErrorText({ children }: { children: ReactNode }) { return <div className="error" role="alert">{children}</div> }
function Status({ value }: { value: string }) {
  return <span className={`status status-${value.toLowerCase()}`}>{value.toLowerCase()}</span>
}

function JobTable({ jobs, actors, select }: { jobs: Job[]; actors: Actor[]; select: (job: Job) => void }) {
  if (!jobs.length) return <Empty>No collection jobs yet.</Empty>
  return <div className="table-scroll"><table><thead><tr><th>Actor</th><th>Status</th><th>Records</th><th>Created</th></tr></thead>
    <tbody>{jobs.map((job) => <tr key={job.id}>
      <td><button className="text-button" onClick={() => select(job)}>{actors.find((actor) => actor.id === job.actor_id)?.name ?? job.actor_id}</button></td>
      <td><Status value={job.status} /></td><td>{counter.format(job.metrics.unique_records)}</td>
      <td>{time.format(new Date(job.created_at))}</td>
    </tr>)}</tbody></table></div>
}

function Overview({ actors, select, openActors }: { actors: Actor[]; select: (job: Job) => void; openActors: () => void }) {
  const metrics = useData<Metrics>('/system/metrics', 3000)
  const jobs = useData<Job[]>('/jobs?limit=6', 2000)
  const totals = metrics.value
  const stats = [
    [Boxes, 'Available Actors', totals?.actors], [Play, 'Running jobs', totals ? totals.jobs.RUNNING ?? 0 : undefined],
    [Database, 'Stored records', totals?.records], [Activity, 'Completed jobs', totals ? totals.jobs.COMPLETED ?? 0 : undefined],
  ] as const
  return <>
    {metrics.error && <ErrorText>{metrics.error}</ErrorText>}
    <div className="metric-grid">{stats.map(([Icon, label, value]) => <section className="panel metric" key={label}>
      <div className="metric-icon"><Icon size={20} /></div><span>{label}</span><strong>{value === undefined ? '—' : counter.format(value)}</strong>
    </section>)}</div>
    <div className="overview-grid">
      <section className="panel"><div className="panel-heading"><h2>Recent jobs</h2><button className="button secondary" onClick={openActors}>Browse Actors</button></div>
        {jobs.error ? <ErrorText>{jobs.error}</ErrorText> : jobs.value ? <JobTable jobs={jobs.value} actors={actors} select={select} /> : <Empty>Loading jobs…</Empty>}
      </section>
      <section className="panel resource"><div className="panel-heading"><h2>System resources</h2></div>
        {([['CPU', totals?.cpu_percent], ['Memory', totals?.memory_percent], ['Disk', totals?.disk_percent]] as const).map(([label, value]) => <div className="resource-row" key={label}>
          <div><span>{label}</span><strong>{value === undefined ? '—' : `${value.toFixed(1)}%`}</strong></div>
          {value !== undefined && <progress aria-label={label} value={value} max={100} />}
        </div>)}
        {totals && <div className="resource-states"><span>Failed <strong>{totals.jobs.FAILED ?? 0}</strong></span><span>Blocked <strong>{totals.jobs.BLOCKED ?? 0}</strong></span></div>}
      </section>
    </div>
  </>
}

function ActorForm({ actor, onSubmit, close, preset, initial }: {
  actor: Actor; onSubmit: (job: Job) => void; close: () => void; preset: Preset | null; initial: Record<string, unknown>
}) {
  const schema = useData<Schema>(`/actors/${actor.id}/schema`)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const properties = schema.value?.input.properties ?? {}
  const required = schema.value?.input.required ?? []

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const action = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null)?.value ?? 'run'
    const input: Record<string, unknown> = {}
    setError('')
    setNotice('')
    setBusy(true)
    try {
      for (const [name, field] of Object.entries(properties)) {
        if (name === 'conditions' && field.items?.enum) {
          input[name] = values.getAll(name).map(String)
          continue
        }
        const raw = String(values.get(name) ?? '').trim()
        const type = field.type ?? field.anyOf?.[0]?.type
        if (!raw) {
          if (type === 'array' && Array.isArray((preset?.input ?? initial)[name])) input[name] = []
          continue
        }
        if (type === 'array') input[name] = raw.split(name === 'start_urls' ? /\r?\n/ : /[\n,]+/).map((item) => item.trim()).filter(Boolean)
        else if (type === 'integer' || type === 'number') input[name] = Number(raw)
        else if (type === 'object') input[name] = JSON.parse(raw)
        else if (type === 'boolean') input[name] = raw === 'true'
        else input[name] = raw
      }
      const dataset_name = String(values.get('dataset_name') ?? '').trim() || null
      const payload = { actor_id: actor.id, input, dataset_name }
      if (action === 'save') {
        const name = String(values.get('preset_name') ?? '').trim() || dataset_name || actor.name
        await change(preset ? `/actor-configs/${preset.id}` : '/actor-configs', preset ? 'PUT' : 'POST', { ...payload, name })
        setNotice(`Saved configuration ${name}.`)
      } else {
        onSubmit(await change<Job>(action === 'preview' ? '/jobs/preview' : '/jobs', 'POST', payload))
      }
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  return <section className="panel form-panel">
    <div className="panel-heading"><h2>{actor.name}</h2><button className="button secondary" onClick={close}>Back to Actors</button></div>
    {schema.error ? <ErrorText>{schema.error}</ErrorText> : !schema.value ? <Empty>Loading Actor schema…</Empty> : <form onSubmit={submit}>
      <div className="form-grid">
        <label className="field"><span>Dataset name</span><input name="dataset_name" placeholder={actor.name} maxLength={100} defaultValue={preset?.dataset_name ?? ''} /></label>
        <label className="field"><span>Configuration name</span><input name="preset_name" maxLength={100} defaultValue={preset?.name ?? ''} /></label>
        {Object.entries(properties).filter(([name]) => !browserFields.has(name)).map(([name, field]) => {
          const isRequired = required.includes(name)
          const fieldType = field.type ?? field.anyOf?.[0]?.type
          const multiline = fieldType === 'object' || name === 'start_urls'
          const value = (preset?.input ?? initial)[name] ?? field.default ?? ''
          const defaultValue = Array.isArray(value) ? value.join(name === 'start_urls' ? '\n' : ', ') : typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value)
          const options = field.enum ?? (field.const ? [field.const] : fieldType === 'boolean' ? ['false', 'true'] : null)
          const itemOptions = name === 'conditions' ? field.items?.enum : undefined
          const placeholders: Record<string, string> = { start_urls: 'One authorized URL per line', allowed_domains: 'Defaults to the starting domains', fields: 'title, text, description, links, images', product_fields: '{"name": {"selector": "h2"}}', field_selectors: '{"title": {"selector": "h2"}}' }
          const placeholder = placeholders[name] ?? (fieldType === 'object' ? '{}' : undefined)
          return <label className={`field ${multiline ? 'wide' : ''}`} key={name}>
            <span>{labels[name] ?? field.title}{isRequired && <span className="required"> *</span>}</span>
            {itemOptions ? <select name={name} multiple defaultValue={Array.isArray(value) ? value : []} aria-describedby="condition-help">
              {itemOptions.map((option) => <option value={option} key={option}>{option[0].toUpperCase() + option.slice(1)}</option>)}
            </select> : options ? <select name={name} defaultValue={defaultValue || options[0]} required={isRequired}>{options.map((option) => <option value={option} key={option}>{({ http: 'HTTP', browser: 'Browser', true: 'Yes', false: 'No', listing_and_detail: 'Listings and details', listing_only: 'Listings only', searxng: 'SearXNG (configured web search)' } as Record<string, string>)[option] ?? option.replaceAll('_', ' ')}</option>)}</select>
              : multiline ? <textarea name={name} rows={name === 'start_urls' ? 3 : 4} placeholder={placeholder} required={isRequired} defaultValue={defaultValue === '{}' ? '' : defaultValue} />
                : <input name={name} type={fieldType === 'number' || fieldType === 'integer' ? 'number' : 'text'} step={fieldType === 'number' ? 'any' : undefined} min={field.minimum ?? field.anyOf?.[0]?.minimum} max={field.maximum ?? field.anyOf?.[0]?.maximum} defaultValue={defaultValue} placeholder={placeholder} required={isRequired} />}
            {itemOptions && <small id="condition-help">Leave blank to collect all conditions.</small>}
            {actor.id === 'discovery' && name === 'provider' && <small>Known URLs, websites, sitemaps and feeds work independently of SearXNG.</small>}
          </label>
        })}
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {notice && <p role="status" className="mb-3">{notice}</p>}
      <div className="button-row">
        <button className="button primary" value="run" disabled={busy}><Play size={16} />Run Actor</button>
        <button className="button secondary" value="preview" disabled={busy}>Sample preview</button>
        <button className="button secondary" value="save" disabled={busy}>{preset ? 'Update configuration' : 'Save configuration'}</button>
      </div>
    </form>}
  </section>
}

function ActorLibrary({ actors, select }: { actors: Actor[]; select: (actor: Actor) => void }) {
  const icons: Record<string, typeof Globe> = { website: Globe, product: ScanSearch, css: SlidersHorizontal }
  const groups = [
    { name: 'Built-in Actors', items: actors.filter(actor => actor.origin === 'built_in') },
    { name: 'Custom developer Actors', items: actors.filter(actor => actor.origin === 'custom') },
  ]
  return <div className="stack">{groups.filter(group => group.items.length).map(group => <section className="stack" key={group.name}>
    <h2>{group.name}</h2>
    <div className="actor-grid">{group.items.map(actor => {
      const Icon = icons[actor.id] ?? Boxes
      return <article className="panel actor" key={actor.id}>
        <div className="metric-icon"><Icon size={22} /></div><h2>{actor.name}</h2><p>{actor.description}</p>
        <div className="actor-meta"><span>{actor.modes.map((mode) => mode === 'http' ? 'HTTP' : 'Browser').join(' · ')}</span><span>v{actor.version}</span></div>
        {actor.origin === 'custom' && <p>Trusted local Python · DataScraper {actor.requires_datascraper}</p>}
        {actor.verification === 'fixture_templates' && <p>Offline templates. Live access requires verification.</p>}
        <button className="button secondary" onClick={() => select(actor)}>Configure</button>
      </article>
    })}</div>
  </section>)}</div>
}

function Jobs({ actors, selected, select, back, openDataset }: { actors: Actor[]; selected: string | null; select: (job: Job) => void; back: () => void; openDataset: (id: string) => void }) {
  const jobs = useData<Job[]>(selected ? null : '/jobs?limit=100', 2000)
  const detail = useData<Job>(selected ? `/jobs/${selected}` : null, 1200)
  const logs = useData<Entry[]>(selected ? `/jobs/${selected}/logs?limit=200` : null, 1400)
  const [actionError, setActionError] = useState('')
  const [busy, setBusy] = useState(false)
  if (!selected) return <section className="panel"><div className="panel-heading"><h2>Job history</h2></div>
    {jobs.error ? <ErrorText>{jobs.error}</ErrorText> : jobs.value ? <JobTable jobs={jobs.value} actors={actors} select={select} /> : <Empty>Loading jobs…</Empty>}
  </section>
  const job = detail.value
  async function act(action: 'cancel' | 'resume' | 'retry') {
    setBusy(true); setActionError('')
    try {
      const result = await change<Job>(`/jobs/${selected}/${action}`, 'POST')
      if (action === 'retry') select(result)
    }
    catch (reason) { setActionError((reason as Error).message) }
    finally { setBusy(false) }
  }
  function stat(key: string) { return counter.format(job?.metrics[key] ?? 0) }
  return <div className="stack"><section className="panel">
    <div className="panel-heading"><h2>{job ? actors.find((actor) => actor.id === job.actor_id)?.name ?? job.actor_id : 'Job details'}</h2>
      <button className="button secondary" onClick={back}>Back to jobs</button></div>
    {detail.error ? <ErrorText>{detail.error}</ErrorText> : !job ? <Empty>Loading job…</Empty> : <div className="detail-body">
      <div className="job-summary"><Status value={job.status} /><span>{job.started_at ? `Started ${time.format(new Date(job.started_at))}` : 'Awaiting worker'}</span></div>
      {job.message && <p>{job.message}</p>}
      <dl className="detail-stats">{[['pages_visited', 'Pages visited'], ['unique_records', 'Unique records'], ['duplicate_records', 'Duplicates'], ['failed_requests', 'Failed requests'], ['retries', 'Retries'], ['blocked_requests', 'Blocked requests']].map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{stat(key)}</dd></div>)}</dl>
      <p className="mb-3">{duration(job.elapsed_seconds)} active · {job.records_per_second.toFixed(2)} records/s
        {job.input.max_records ? ` · ${stat('unique_records')} of ${counter.format(job.input.max_records)} target records` : ''}
        {job.eta_seconds !== null ? ` · About ${duration(job.eta_seconds)} to target at current rate` : ''}
      </p>
      {['product', 'marketplace'].includes(job.actor_id) && <dl className="detail-stats" aria-label="Product extraction diagnostics">{[
        ['listing_pages', 'Listing pages'], ['details_queued', 'Detail URLs queued'], ['detail_pages', 'Detail pages visited'],
        ['details_extracted', 'Details extracted'], ['detail_request_failures', 'Detail request failures'],
        ['detail_extraction_failures', 'Detail extraction failures'], ['fallback_records', 'Listing fallback records'],
        ['pages_without_products', 'Pages with no product data'], ['invalid_records', 'Validation rejections'],
        ['filtered_records', 'Filtered products'], ['malformed_metadata', 'Malformed metadata'],
      ].map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{stat(key)}</dd></div>)}</dl>}
      {Boolean(job.metrics.details_complete || job.metrics.details_partial) && <details className="mb-3">
        <summary>{stat('details_complete')} complete detail extractions · {stat('details_partial')} partial</summary>
        <dl className="detail-stats" aria-label="Fields found on detail pages">{[
          ['detail_field_description', 'Description'], ['detail_field_location', 'Location'],
          ['detail_field_category', 'Category'], ['detail_field_subcategory', 'Subcategory'],
          ['detail_field_published_at', 'Publication date'], ['detail_unparsed_publication_date', 'Unparsed date labels'],
          ['detail_field_brand', 'Brand'], ['detail_field_model', 'Model'], ['detail_field_image', 'Product images'],
        ].map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{stat(key)}</dd></div>)}</dl>
      </details>}
      {(job.actor_id === 'images' || (job.metrics.image_download_attempts ?? 0) > 0) && <p className="mb-3">{stat('image_downloads')} of {stat('image_download_attempts')} image downloads succeeded · {stat('image_download_failures')} failed or blocked{job.metrics.image_storage_limits ? ` · ${stat('image_storage_limits')} reached the storage limit` : ''}.</p>}
      {Boolean(job.metrics.image_reuses) && <p className="mb-3">{stat('image_reuses')} image files reused.</p>}
      <div className="button-row">
        {job.dataset_id && <button className="button primary" onClick={() => openDataset(job.dataset_id)}>View dataset</button>}
        {['QUEUED', 'RUNNING'].includes(job.status) && <button className="button secondary" disabled={busy} onClick={() => act('cancel')}>Cancel job</button>}
        {job.dataset_id && ['INTERRUPTED', 'CANCELLED'].includes(job.status) && <button className="button secondary" disabled={busy} onClick={() => act('resume')}>Resume job</button>}
        {['FAILED', 'PARTIAL'].includes(job.status) && <button className="button secondary" disabled={busy} onClick={() => act('retry')}>Retry job</button>}
      </div>
      {actionError && <ErrorText>{actionError}</ErrorText>}
    </div>}
  </section><section className="panel"><div className="panel-heading"><h2>Job log</h2></div>
    {logs.error ? <ErrorText>{logs.error}</ErrorText> : logs.value ? <ul className="logs">{logs.value.map((entry) => <li key={entry.id}><time>{time.format(new Date(entry.created_at))}</time><b>{entry.level}</b><span>{entry.message}</span></li>)}</ul> : <Empty>Loading log…</Empty>}
  </section></div>
}

function DatasetFile({ select }: { select: (id: string) => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const format = file?.name.split('.').at(-1)?.toLowerCase()

  async function upload(action: 'verify' | 'restore' | 'import') {
    if (!file || !format) return
    setBusy(true); setNotice(''); setError('')
    try {
      const path = action === 'import' ? `/datasets/import?fmt=${format}&name=${encodeURIComponent(file.name.slice(0, 100))}` : `/datasets/${action}`
      if (action === 'verify') {
        const manifest = await api<{ record_count: number }>(path, { method: 'POST', body: file })
        setNotice(`Backup verified. ${counter.format(manifest.record_count)} records.`)
      } else {
        const dataset = await api<Dataset>(path, { method: 'POST', body: file })
        select(dataset.id)
      }
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  return <section className="panel">
    <div className="panel-heading"><h2>Import or restore</h2></div>
    <div className="detail-body">
      <label className="field"><span>Choose a JSON, JSONL, CSV, or DataScraper ZIP file</span>
        <input type="file" accept=".json,.jsonl,.csv,.zip" onChange={(event) => { setFile(event.target.files?.[0] ?? null); setNotice(''); setError('') }} />
      </label>
      <div className="button-row mt-3">
        {format === 'zip' ? <><button className="button secondary" disabled={busy} onClick={() => upload('verify')}>Verify backup</button><button className="button primary" disabled={busy} onClick={() => upload('restore')}>Restore dataset</button></>
          : <button className="button primary" disabled={busy || !format || !['csv', 'json', 'jsonl'].includes(format)} onClick={() => upload('import')}>Import dataset</button>}
      </div>
      {notice && <p role="status" className="mt-3">{notice}</p>}{error && <ErrorText>{error}</ErrorText>}
    </div>
  </section>
}

function DatasetList({ select }: { select: (id: string) => void }) {
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const datasets = useData<Dataset[]>(`/datasets?limit=101&offset=${offset}`, 3000)
  async function consolidate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError('')
    const name = String(new FormData(event.currentTarget).get('dataset_name') ?? '').trim()
    try {
      const result = await change<Dataset>('/datasets/consolidate', 'POST', { dataset_ids: selected, name })
      select(result.id)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="stack"><section className="panel"><div className="panel-heading"><h2>Stored datasets</h2></div>
    {datasets.error ? <ErrorText>{datasets.error}</ErrorText> : !datasets.value ? <Empty>Loading datasets…</Empty> : !datasets.value.length ? <Empty>Run an Actor to create your first dataset.</Empty> : <div className="table-scroll"><table>
      <thead><tr><th>Select</th><th>Dataset</th><th>Records</th><th>Created</th></tr></thead>
      <tbody>{datasets.value.slice(0, 100).map((item) => <tr key={item.id}>
        <td><input type="checkbox" aria-label={`Select ${item.name}`} checked={selected.includes(item.id)}
          disabled={busy || (!selected.includes(item.id) && selected.length >= 50)}
          onChange={event => setSelected(values => event.target.checked ? [...values, item.id] : values.filter(id => id !== item.id))} /></td>
        <td><button className="text-button" onClick={() => select(item.id)}>{item.name}</button></td><td>{counter.format(item.record_count)}</td><td>{time.format(new Date(item.created_at))}</td>
      </tr>)}</tbody>
    </table></div>}
    {(offset > 0 || (datasets.value?.length ?? 0) > 100) && <div className="pagination">
      <button className="button secondary" disabled={!offset} onClick={() => setOffset(offset - 100)}>Previous</button>
      <span>Page {offset / 100 + 1}</span>
      <button className="button secondary" disabled={(datasets.value?.length ?? 0) <= 100} onClick={() => setOffset(offset + 100)}>Next</button>
    </div>}
    {Boolean(selected.length) && <form className="detail-body button-row" onSubmit={consolidate}>
      <label className="field"><span>Consolidated dataset name</span><input name="dataset_name" maxLength={100} required /></label>
      <button className="button primary self-end" disabled={busy || selected.length < 2}>
        {busy ? 'Consolidating…' : `Consolidate ${selected.length} batches`}
      </button>
      {error && <ErrorText>{error}</ErrorText>}
    </form>}
  </section><DatasetFile select={select} /></div>
}

function DatasetDetail({ id, back, useUrls }: { id: string; back: () => void; useUrls: (actor: string, urls: string[]) => void }) {
  const [searchField, setSearchField] = useState('')
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const [urlBatch, setUrlBatch] = useState(0)
  const [backupError, setBackupError] = useState('')
  const [backingUp, setBackingUp] = useState(false)
  const [includeImages, setIncludeImages] = useState(true)
  const [includeExportImages, setIncludeExportImages] = useState(true)
  const [exportStart, setExportStart] = useState('')
  const [exportLimit, setExportLimit] = useState('')
  const [hidden, setHidden] = useState<string[]>([])
  const [deleteName, setDeleteName] = useState('')
  const dataset = useData<Dataset>(`/datasets/${id}`, 2500)
  const records = useData<Record<string, unknown>[]>(`/datasets/${id}/records?limit=26&offset=${offset}&search=${encodeURIComponent(search)}`, 2500)
  const quality = useData<{ total: number; downloaded_images: number; product_records: number; unique_product_images: number; product_image_bytes: number; discovery_records: number; fields: { field: string; missing: number; present: number }[] }>(`/datasets/${id}/quality`, (dataset.value?.record_count ?? 0) >= 10000 ? 0 : 5000)
  const exports = useData<{ id: string; filename: string; format: string; created_at: string }[]>(`/datasets/${id}/exports`, 3000)
  const rows = records.value?.slice(0, 25) ?? []
  const columns = quality.value?.fields.map(({ field }) => field) ?? [...new Set(rows.flatMap((row) => Object.keys(row)))].filter((key) => rows.some((row) => row[key] !== null))
  const keys = columns.filter((key) => !hidden.includes(key))
  const selector = new URLSearchParams()
  if (search) selector.set('search', search)
  if (hidden.length) selector.set('columns', keys.join(','))
  if (Number(exportStart) > 1) selector.set('offset', String(Number(exportStart) - 1))
  if (Number(exportLimit) > 0) selector.set('limit', exportLimit)
  const exportParams = selector.size ? `?${selector}` : ''
  const zipParams = new URLSearchParams(selector)
  zipParams.set('include_images', String(includeExportImages))
  async function remove() {
    setBackingUp(true); setBackupError('')
    try { await change(`/datasets/${id}?confirmation=${encodeURIComponent(id)}`, 'DELETE'); back() }
    catch (reason) { setBackupError((reason as Error).message) }
    finally { setBackingUp(false) }
  }
  async function reuseUrls(actor: string) {
    setBackupError('')
    try {
      const urls = await api<string[]>(`/datasets/${id}/discovered-urls?offset=${urlBatch * 100}&search=${encodeURIComponent(search)}`)
      if (urls.length) useUrls(actor, urls)
      else setBackupError('There are no usable URLs in this selection.')
    } catch (reason) { setBackupError((reason as Error).message) }
  }
  async function backup() {
    setBackingUp(true); setBackupError('')
    try {
      const response = await fetch(`/api/datasets/${id}/backup?include_images=${includeImages && Boolean(quality.value?.downloaded_images)}`, { method: 'POST' })
      if (!response.ok) throw new Error((await response.json()).detail ?? 'Backup failed')
      const url = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = url
      link.download = response.headers.get('content-disposition')?.match(/filename="([^"]+)"/)?.[1] ?? `${id}.zip`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (reason) { setBackupError((reason as Error).message) }
    finally { setBackingUp(false) }
  }
  return <section className="panel"><div className="panel-heading"><h2>{dataset.value?.name ?? 'Dataset details'}</h2><button className="button secondary" onClick={back}>Back to datasets</button></div>
    {dataset.error ? <ErrorText>{dataset.error}</ErrorText> : dataset.value && <div className="dataset-tools">
      <form onSubmit={(event) => { event.preventDefault(); setOffset(0); setUrlBatch(0); setSearch(searchField.trim()) }} className="button-row">
        <input aria-label="Search records" placeholder="Search records" value={searchField} maxLength={200} onChange={(event) => setSearchField(event.target.value)} /><button className="button secondary">Search</button>
      </form>
      <div className="button-row" aria-label="Export formats">{['json', 'csv', 'jsonl'].map((format) => <a key={format} className="button secondary" href={`/api/datasets/${id}/export/${format}${exportParams}`}>{format.toUpperCase()}</a>)}
        {Boolean(quality.value?.downloaded_images || quality.value?.product_records) && <a className="button secondary" href={`/api/datasets/${id}/export/zip?${zipParams}`}>
          {quality.value?.product_records ? includeExportImages && quality.value.downloaded_images ? 'Products + images ZIP' : 'Products ZIP' : 'Images ZIP'}
        </a>}
        {Boolean(quality.value?.downloaded_images) && <label className="inline-option"><input type="checkbox" checked={includeImages} onChange={(event) => setIncludeImages(event.target.checked)} /> Back up images</label>}
        <button className="button secondary" disabled={backingUp} onClick={backup}>{backingUp ? 'Working…' : 'ZIP backup'}</button>
      </div>
      <details><summary>Export range</summary><div className="button-row mt-3">
        <label className="field"><span>First matching record</span><input type="number" min={1} max={1000001} placeholder="1" value={exportStart} onChange={event => setExportStart(event.target.value)} /></label>
        <label className="field"><span>Maximum records to export</span><input type="number" min={1} max={1000000} placeholder="All" value={exportLimit} onChange={event => setExportLimit(event.target.value)} /></label>
        {Boolean(quality.value?.product_records && quality.value.downloaded_images) && <label className="inline-option self-end"><input type="checkbox" checked={includeExportImages} onChange={event => setIncludeExportImages(event.target.checked)} /> Include files in product ZIP</label>}
      </div></details>
    </div>}
    {backupError && <ErrorText>{backupError}</ErrorText>}
    {records.error ? <ErrorText>{records.error}</ErrorText> : !records.value ? <Empty>Loading records…</Empty> : !rows.length ? <Empty>No matching records.</Empty> : <div className="table-scroll"><table className="record-table">
      <thead><tr>{keys.map((key) => <th key={key}>{key.replaceAll('_', ' ')}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{keys.map((key) => <td key={key}>{row[key] === null || row[key] === undefined ? '—' : typeof row[key] === 'object' ? JSON.stringify(row[key]) : String(row[key])}</td>)}</tr>)}</tbody>
    </table></div>}
    <div className="pagination"><button disabled={!offset} className="button secondary" onClick={() => setOffset(offset - 25)}>Previous</button><span>Page {offset / 25 + 1}</span><button disabled={(records.value?.length ?? 0) < 26} className="button secondary" onClick={() => setOffset(offset + 25)}>Next</button></div>
    {dataset.value && <div className="detail-body workspace-details">
      {Boolean(quality.value?.discovery_records) && <div className="button-row">
        {(quality.value?.discovery_records ?? 0) > 100 && <label className="inline-option">URL batch <select value={urlBatch} onChange={(event) => setUrlBatch(Number(event.target.value))}>
          {Array.from({ length: Math.ceil((quality.value?.discovery_records ?? 0) / 100) }, (_, index) => <option key={index} value={index}>{index + 1}</option>)}
        </select></label>}
        <button className="button secondary" onClick={() => reuseUrls('product')}>Use URLs in Product Scraper</button>
        <button className="button secondary" onClick={() => reuseUrls('marketplace')}>Use URLs in Marketplace</button>
      </div>}
      {quality.value && <details><summary>Columns and data quality</summary>
        <p>{counter.format(quality.value.total)} records{quality.value.unique_product_images ? ` · ${counter.format(quality.value.unique_product_images)} unique images · ${(quality.value.product_image_bytes / 1024).toFixed(1)} KiB` : ''}</p>
        <div className="column-list">
        {quality.value.fields.map(({ field, missing, present }) => <label key={field} className="inline-option"><input type="checkbox" checked={!hidden.includes(field)} disabled={keys.length === 1 && keys[0] === field} onChange={(event) => setHidden(current => event.target.checked ? current.filter(item => item !== field) : [...current, field])} /> <span>{field.replaceAll('_', ' ')} · {counter.format(present)} present · {counter.format(missing)} missing</span></label>)}
      </div></details>}
      {exports.value && <details><summary>Export history</summary>{exports.value.length ? <ul className="export-list">{exports.value.map(item => <li key={item.id}>{item.format.toUpperCase()} · {time.format(new Date(item.created_at))} · {item.filename}</li>)}</ul> : <p>No retained exports yet.</p>}</details>}
      <details><summary>Delete dataset</summary><form className="button-row mt-3" onSubmit={(event) => { event.preventDefault(); if (deleteName === dataset.value?.name) void remove() }}>
        <label className="field"><span>Type the dataset name to confirm</span><input value={deleteName} onChange={(event) => setDeleteName(event.target.value)} /></label>
        <button className="button danger self-end" disabled={backingUp || deleteName !== dataset.value.name}>Delete dataset</button>
      </form></details>
    </div>}
  </section>
}

function AutomationPage({ edit, openJob }: { edit: (preset: Preset) => void; openJob: (id: string) => void }) {
  const presets = useData<Preset[]>('/actor-configs?limit=100', 1800)
  const schedules = useData<Schedule[]>('/schedules?limit=100', 1800)
  const [selected, setSelected] = useState<Preset | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  async function action(run: () => Promise<unknown>) {
    setError(''); setNotice(''); setBusy(true)
    try { await run() }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  async function importTemplate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const file = new FormData(form).get('template')
    if (!(file instanceof File)) return
    await action(async () => {
      const result = await api<Preset>('/actor-configs/import', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: file,
      })
      form.reset()
      setNotice(`Imported ${result.name}. Open it to review the configuration.`)
    })
  }
  async function exportTemplate(preset: Preset) {
    await action(async () => {
      const template = await api<unknown>(`/actor-configs/${preset.id}/export`)
      const url = URL.createObjectURL(new Blob([JSON.stringify(template, null, 2) + '\n'], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      const name = preset.name.replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '').toLowerCase()
      link.download = `${name || 'actor'}-template.json`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    })
  }
  async function duplicate(preset: Preset) {
    await action(async () => {
      const result = await change<Preset>('/actor-configs', 'POST', {
        name: `${preset.name.slice(0, 95)} copy`, actor_id: preset.actor_id,
        input: preset.input, dataset_name: preset.dataset_name,
      })
      setNotice(`Created ${result.name}. Open it to customize the copy.`)
    })
  }
  async function schedule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected) return
    const data = new FormData(event.currentTarget)
    await action(async () => {
      const first = String(data.get('first') || '')
      await change('/schedules', 'POST', {
        name: data.get('name'), actor_id: selected.actor_id, input: selected.input, dataset_name: selected.dataset_name,
        interval_seconds: Number(data.get('minutes')) * 60, first_run_at: first ? new Date(first).toISOString() : null,
      })
      setSelected(null)
    })
  }
  return <div className="stack">
    {(error || presets.error || schedules.error) && <ErrorText>{error || presets.error || schedules.error}</ErrorText>}
    {notice && <p role="status">{notice}</p>}
    <section className="panel"><div className="panel-heading"><h2>Saved configurations</h2></div>
      <form className="detail-body button-row" onSubmit={importTemplate}>
        <label className="field"><span>Template JSON file</span><input type="file" name="template" accept=".json,application/json" required /></label>
        <button className="button secondary" disabled={busy}>Import template</button>
      </form>
      {!presets.value ? <Empty>Loading configurations…</Empty> : !presets.value.length ? <Empty>Save a configuration from an Actor form to reuse it here.</Empty> : <div className="table-scroll"><table><thead><tr><th>Configuration</th><th>Actor</th><th>Actions</th></tr></thead><tbody>
        {presets.value.map(preset => <tr key={preset.id}><td>{preset.name}</td><td>{preset.actor_id}</td><td><div className="button-row">
          <button className="button secondary" onClick={() => edit(preset)}>Open</button>
          <button className="button secondary" disabled={busy} onClick={() => duplicate(preset)}>Duplicate</button>
          <button className="button secondary" disabled={busy} onClick={() => exportTemplate(preset)}>Export template</button>
          <button className="button secondary" onClick={() => setSelected(preset)}>Schedule</button>
          <button className="button secondary" disabled={busy} onClick={() => { if (window.confirm(`Remove configuration ${preset.name}?`)) void action(() => change(`/actor-configs/${preset.id}`, 'DELETE')) }}>Remove</button>
        </div></td></tr>)}
      </tbody></table></div>}
      {selected && <form className="detail-body" onSubmit={schedule} key={selected.id}><h2>Schedule {selected.name}</h2><div className="form-grid mt-3">
        <label className="field"><span>Schedule name</span><input name="name" defaultValue={selected.name} maxLength={100} required /></label>
        <label className="field"><span>Repeat every (minutes)</span><input name="minutes" type="number" min={1} max={525600} defaultValue={60} required /></label>
        <label className="field"><span>First run (local time)</span><input name="first" type="datetime-local" /></label>
      </div><div className="button-row"><button className="button primary" disabled={busy}>Create schedule</button><button type="button" className="button secondary" onClick={() => setSelected(null)}>Cancel</button></div></form>}
    </section>
    <section className="panel"><div className="panel-heading"><h2>Schedules</h2></div>
      {!schedules.value ? <Empty>Loading schedules…</Empty> : !schedules.value.length ? <Empty>No schedules yet.</Empty> : <div className="table-scroll"><table><thead><tr><th>Name</th><th>State</th><th>Next run</th><th>Actions</th></tr></thead><tbody>
        {schedules.value.map(item => <tr key={item.id}><td>{item.name}</td><td>{item.enabled ? 'Enabled' : 'Disabled'}</td><td>{item.enabled ? time.format(new Date(item.next_run * 1000)) : '—'}</td><td><div className="button-row">
          {item.last_job_id && <button className="button secondary" onClick={() => openJob(item.last_job_id!)}>Last job</button>}
          <button className="button secondary" disabled={busy} onClick={() => action(() => change(`/schedules/${item.id}`, 'PATCH', { enabled: !item.enabled }))}>{item.enabled ? 'Disable' : 'Enable'}</button>
          <button className="button secondary" disabled={busy} onClick={() => { if (window.confirm(`Remove schedule ${item.name}?`)) void action(() => change(`/schedules/${item.id}`, 'DELETE')) }}>Remove</button>
        </div></td></tr>)}
      </tbody></table></div>}
    </section>
  </div>
}

const settingLabels: Record<string, string> = {
  http_concurrency_limit: 'HTTP page concurrency limit', browser_concurrency_limit: 'Browser page concurrency limit',
  request_timeout_seconds: 'Request timeout (seconds)', request_delay_minimum: 'Minimum request delay (seconds)',
  log_entries_per_job: 'Log entries retained per job', min_free_disk_mib: 'Minimum free disk space (MiB)',
}

function SettingsPage() {
  const settings = useData<SettingsData>('/settings')
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError(''); setSaved(false); setBusy(true)
    try {
      const values = new FormData(event.currentTarget)
      await change('/settings', 'PATCH', Object.fromEntries([...values].map(([key, value]) => [key, Number(value)])))
      setSaved(true)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel form-panel"><div className="panel-heading"><h2>Local collection limits</h2></div>
    {settings.error ? <ErrorText>{settings.error}</ErrorText> : !settings.value ? <Empty>Loading settings…</Empty> : <form onSubmit={submit}>
      <p className="mb-3">Storage directory · {settings.value.storage_directory}</p><p className="mb-3">Concurrent jobs · {settings.value.worker_limit}</p>
      <p className="mb-3">Upstream proxy · {settings.value.upstream_proxy_configured ? 'Configured through local environment' : 'Disabled'}</p>
      <div className="form-grid">{Object.entries(settingLabels).map(([key, label]) => <label className="field" key={key}><span>{label}</span><input name={key} type="number" step={key === 'request_delay_minimum' ? 'any' : 1} defaultValue={String(settings.value?.[key] ?? '')} required /></label>)}</div>
      {error && <ErrorText>{error}</ErrorText>}{saved && <p role="status" className="mb-3">Settings saved.</p>}
      <button className="button primary" disabled={busy}>Save settings</button>
    </form>}
  </section>
}

function App() {
  const [page, setPage] = useState<Page>('Overview')
  const [actor, setActor] = useState<Actor | null>(null)
  const [preset, setPreset] = useState<Preset | null>(null)
  const [initial, setInitial] = useState<Record<string, unknown>>({})
  const [job, setJob] = useState<string | null>(null)
  const [dataset, setDataset] = useState<string | null>(null)
  const actors = useData<Actor[]>('/actors', 5000)
  const health = useData<{ status: string }>('/health', 5000)
  function navigate(next: Page) { setActor(null); setPreset(null); setInitial({}); setJob(null); setDataset(null); setPage(next) }
  function openJob(item: Job) { setJob(item.id); setPage('Jobs') }
  function openDataset(id: string) { setDataset(id); setPage('Datasets') }
  function openActor(id: string, preset: Preset | null, initial: Record<string, unknown>) {
    setActor(actors.value?.find(candidate => candidate.id === id) ?? null)
    setPreset(preset); setInitial(initial); setPage('Actors')
  }
  function useDiscoveredUrls(id: string, urls: string[]) {
    const config: Record<string, unknown> = { start_urls: urls, start_url_type: 'detail', max_pages: urls.length, max_records: urls.length }
    if (id === 'marketplace') {
      const hosts = urls.map(url => new URL(url).hostname)
      if (hosts.every(host => host === 'mudah.my' || host.endsWith('.mudah.my'))) config.template = 'mudah'
      if (hosts.every(host => host === 'carousell.com' || host.endsWith('.carousell.com'))) config.template = 'carousell'
    }
    openActor(id, null, config)
  }
  return <div className="shell">
    <aside className="sidebar"><button className="brand" onClick={() => navigate('Overview')}><span><Layers3 size={24} /></span>DataScraper</button>
      <nav aria-label="Main navigation">{navigation.map(({ page: item, icon: Icon }) => <button key={item} aria-current={page === item ? 'page' : undefined} onClick={() => navigate(item)}><Icon size={19} />{item}</button>)}</nav>
      <div className="connection"><i data-connected={Boolean(health.value)} />{health.error ? 'Backend unavailable' : health.value ? 'Local backend connected' : 'Connecting to backend'}</div>
    </aside>
    <main id="content" className="workspace">
      <header><div><h1>{page}</h1><p>{pageDescription[page]}</p></div>{page === 'Overview' && <button className="button primary" onClick={() => navigate('Actors')}><Play size={16} />New collection</button>}</header>
      {page === 'Overview' && <Overview actors={actors.value ?? []} select={openJob} openActors={() => navigate('Actors')} />}
      {page === 'Actors' && (actor ? <ActorForm key={`${actor.id}-${preset?.id ?? 'new'}`} actor={actor} onSubmit={openJob} close={() => navigate('Actors')} preset={preset} initial={initial} /> : actors.error ? <ErrorText>{actors.error}</ErrorText> : actors.value ? <ActorLibrary actors={actors.value} select={(item) => openActor(item.id, null, {})} /> : <Empty>Loading Actors…</Empty>)}
      {page === 'Jobs' && <Jobs key={job ?? 'list'} actors={actors.value ?? []} selected={job} select={openJob} back={() => setJob(null)} openDataset={openDataset} />}
      {page === 'Datasets' && (dataset ? <DatasetDetail key={dataset} id={dataset} back={() => setDataset(null)} useUrls={useDiscoveredUrls} /> : <DatasetList select={openDataset} />)}
      {page === 'Automation' && <AutomationPage edit={item => openActor(item.actor_id, item, {})} openJob={id => { setJob(id); setPage('Jobs') }} />}
      {page === 'Settings' && <SettingsPage />}
    </main>
  </div>
}

createRoot(document.getElementById('root')!).render(<App />)
