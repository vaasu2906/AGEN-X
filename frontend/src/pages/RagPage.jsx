import { useEffect, useState } from 'react'
import {
  AudioLines,
  BookOpen,
  Code2,
  Database,
  FileText,
  Image as ImageIcon,
  Layers,
  Loader2,
  Plus,
  Search,
  Sparkles,
  Table2,
  Trash2,
  Upload,
} from 'lucide-react'
import api from '../lib/api'

const MODALITIES = ['all', 'text', 'code', 'document', 'table', 'image', 'audio']

function ModalityBadge({ modality }) {
  const colors = {
    image: 'bg-purple-500/15 text-purple-300 border-purple-500/30',
    code: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
    document: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    table: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
    audio: 'bg-pink-500/15 text-pink-300 border-pink-500/30',
    text: 'bg-lime/15 text-lime border-lime/30',
  }
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
        colors[modality] || colors.text
      }`}
    >
      {modality === 'image' && <ImageIcon size={10} />}
      {modality === 'code' && <Code2 size={10} />}
      {modality === 'table' && <Table2 size={10} />}
      {modality === 'audio' && <AudioLines size={10} />}
      {(!modality || modality === 'text' || modality === 'document') && <FileText size={10} />}
      {modality || 'text'}
    </span>
  )
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(new Error('Failed to read selected file.'))
    reader.readAsDataURL(file)
  })
}

export default function RagPage() {
  const [docs, setDocs] = useState([])
  const [stats, setStats] = useState({})
  const [filterModality, setFilterModality] = useState('all')
  const [queryText, setQueryText] = useState('')
  const [queryModality, setQueryModality] = useState('all')
  const [rerank, setRerank] = useState(false)
  const [queryImage, setQueryImage] = useState('')
  const [querying, setQuerying] = useState(false)
  const [queryResult, setQueryResult] = useState(null)

  const [ingestMode, setIngestMode] = useState('file')
  const [selectedFile, setSelectedFile] = useState(null)
  const [textTitle, setTextTitle] = useState('architecture_notes.md')
  const [textBody, setTextBody] = useState('')
  const [caption, setCaption] = useState('')
  const [collection, setCollection] = useState('default')
  const [useVision, setUseVision] = useState(true)
  const [ingesting, setIngesting] = useState(false)
  const [error, setError] = useState('')
  const [statusMsg, setStatusMsg] = useState('')

  async function loadDocuments(mod = filterModality) {
    try {
      const res = await api.listRagDocuments('', mod)
      setDocs(res.documents || [])
      setStats(res.stats || {})
    } catch {
      /* offline */
    }
  }

  useEffect(() => {
    loadDocuments(filterModality)
  }, [filterModality])

  async function handleQuery(e) {
    e.preventDefault()
    if (!queryText.trim() && !queryImage) return
    setQuerying(true)
    setError('')
    try {
      const res = await api.queryRag({
        question: queryText.trim() || 'Analyze the attached query image',
        top_k: 5,
        modality: queryModality,
        generate_answer: true,
        rerank,
        image_base64: queryImage || undefined,
      })
      setQueryResult(res)
    } catch (err) {
      setError(err?.message || 'RAG query failed.')
    } finally {
      setQuerying(false)
    }
  }

  async function handleIngest(e) {
    e.preventDefault()
    setError('')
    setStatusMsg('')
    setIngesting(true)
    try {
      let payload
      if (ingestMode === 'file') {
        if (!selectedFile) throw new Error('Choose a file or image to ingest.')
        const dataUrl = await readFileAsDataUrl(selectedFile)
        payload = {
          filename: selectedFile.name,
          content_base64: dataUrl,
          collection: collection || 'default',
          caption: caption.trim() || undefined,
          caption_with_vlm: useVision,
        }
      } else {
        if (!textBody.trim()) throw new Error('Enter content text or code to index.')
        payload = {
          title: textTitle.trim() || 'note.md',
          text: textBody,
          collection: collection || 'default',
          caption: caption.trim() || undefined,
        }
      }
      const res = await api.ingestRag(payload)
      setStatusMsg(`Indexed "${res.document?.filename}" (${res.document?.modality}, ${res.document?.chunk_count} chunk(s)).`)
      setSelectedFile(null)
      setTextBody('')
      setCaption('')
      await loadDocuments(filterModality)
    } catch (err) {
      setError(err?.message || 'Ingestion failed.')
    } finally {
      setIngesting(false)
    }
  }

  async function handleDelete(docId) {
    setError('')
    try {
      await api.deleteRagDocument(docId)
      await loadDocuments(filterModality)
    } catch (err) {
      setError(err?.message || 'Delete failed.')
    }
  }

  async function handleQueryImagePick(e) {
    const f = e.target.files?.[0]
    if (!f) return
    try {
      const dataUrl = await readFileAsDataUrl(f)
      setQueryImage(dataUrl)
    } catch (err) {
      setError(err?.message || 'Failed to read query image.')
    }
  }

  return (
    <div className="mx-auto max-w-[1360px] px-5 pb-16 pt-8 sm:px-8">
      {/* Header & Multi-Model Telemetry */}
      <div className="mb-8 flex flex-col justify-between gap-4 lg:flex-row lg:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2 text-[10px] font-bold tracking-[.16em] text-lime">
            <Layers size={13} />MULTIMODAL & MULTI-MODEL RAG
          </div>
          <h1 className="font-display text-3xl font-semibold tracking-tight text-[#eee]">
            Knowledge Base & Retrieval Studio
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-[#85867f]">
            Index PDFs, Word docs, slides, spreadsheets, code, audio transcripts, and images. Combines configurable dense embeddings, BM25 lexical fusion, Vision-Language captioning, and optional cross-model LLM reranking.
          </p>
        </div>

        <div className="flex flex-wrap gap-2 text-[11px]">
          <div className="rounded-xl border border-line bg-[#171815] px-3 py-2 text-[#cfcfc7]">
            <span className="text-[#787971]">Docs:</span> <strong>{stats.total_documents || 0}</strong> ({stats.total_chunks || 0} chunks)
          </div>
          <div className="rounded-xl border border-line bg-[#171815] px-3 py-2 text-[#cfcfc7]">
            <span className="text-[#787971]">Embed:</span>{' '}
            <strong className="text-lime">{stats.embedding_provider || 'auto'}</strong> · {stats.embedding_model || 'local'}
          </div>
          <div className="rounded-xl border border-line bg-[#171815] px-3 py-2 text-[#cfcfc7]">
            <span className="text-[#787971]">Vision:</span>{' '}
            <strong>{stats.vision_provider || 'auto'}</strong> · {stats.vision_model || 'llava'}
          </div>
        </div>
      </div>

      {error && (
        <div className="mb-5 rounded-xl border border-red-500/40 bg-red-950/25 px-4 py-3 text-xs text-red-200">
          {error}
        </div>
      )}
      {statusMsg && (
        <div className="mb-5 rounded-xl border border-lime/30 bg-lime/[.07] px-4 py-3 text-xs text-lime">
          {statusMsg}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: Multimodal Query + Grounded Citations */}
        <section className="space-y-5 lg:col-span-7">
          <form onSubmit={handleQuery} className="rounded-2xl border border-line bg-[#141512] p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-bold text-white">
                <Search size={15} className="text-lime" />
                Multimodal Grounded Q&A
              </h2>
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#c7c7bf]">
                <input
                  type="checkbox"
                  checked={rerank}
                  onChange={(e) => setRerank(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
                />
                Cross-Model LLM Rerank
              </label>
            </div>

            <textarea
              rows={3}
              value={queryText}
              onChange={(e) => setQueryText(e.target.value)}
              placeholder="Ask a question across your indexed documents, spreadsheets, codebases, and images..."
              className="w-full rounded-xl border border-line bg-[#191a17] p-3 text-xs text-white outline-none focus:border-lime/50 placeholder:text-[#666760]"
            />

            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] text-[#85867f]">Modality:</span>
                <select
                  value={queryModality}
                  onChange={(e) => setQueryModality(e.target.value)}
                  className="rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1.5 text-xs text-white outline-none"
                >
                  {MODALITIES.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>

                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[#1b1c19] px-3 py-1.5 text-[11px] text-[#d6d6cf] hover:border-lime/40">
                  <ImageIcon size={12} className="text-lime" />
                  {queryImage ? 'Image Attached' : 'Attach Query Image'}
                  <input type="file" accept="image/*" onChange={handleQueryImagePick} className="hidden" />
                </label>
                {queryImage && (
                  <button
                    type="button"
                    onClick={() => setQueryImage('')}
                    className="text-[11px] text-red-300 hover:underline"
                  >
                    Clear image
                  </button>
                )}
              </div>

              <button
                type="submit"
                disabled={querying || (!queryText.trim() && !queryImage)}
                className="inline-flex items-center gap-2 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
              >
                {querying ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                {querying ? 'Retrieving...' : 'Ask Knowledge Base'}
              </button>
            </div>
          </form>

          {queryResult && (
            <div className="space-y-4 rounded-2xl border border-line bg-[#141512] p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
                <span className="text-xs font-bold text-lime">Grounded Response</span>
                <span className="font-mono text-[10px] text-[#85867f]">
                  Gen: {queryResult.generation_model} · Embed: {queryResult.embedding_telemetry?.model || 'local'}
                  {queryResult.reranked ? ' · Reranked' : ''}
                </span>
              </div>

              {queryResult.vision_query_caption && (
                <div className="rounded-lg border border-purple-500/30 bg-purple-950/20 px-3 py-2 text-[11px] text-purple-200">
                  <strong>Query Image Analysis:</strong> {queryResult.vision_query_caption}
                </div>
              )}

              <div className="whitespace-pre-wrap text-xs leading-6 text-[#e8e8e1]">
                {queryResult.answer}
              </div>

              {queryResult.citations?.length > 0 && (
                <div className="border-t border-line pt-4 space-y-2.5">
                  <div className="text-[11px] font-semibold text-[#aaa]">
                    Retrieved Sources & Citations ({queryResult.citations.length})
                  </div>
                  {queryResult.citations.map((c) => (
                    <div key={c.index} className="rounded-xl border border-line bg-[#171815] p-3 text-[11px]">
                      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="rounded bg-lime/15 px-1.5 py-0.5 font-mono text-[10px] font-bold text-lime">
                            [{c.index}]
                          </span>
                          <span className="font-semibold text-white">{c.filename}</span>
                          <ModalityBadge modality={c.modality} />
                          <span className="text-[#7d7e76]">§{c.section}</span>
                        </div>
                        <span className="font-mono text-[10px] text-emerald-400">score {c.score}</span>
                      </div>
                      <p className="text-[#b8b9b0]">{c.excerpt}</p>
                      {c.image_data_url && (
                        <img
                          src={c.image_data_url}
                          alt={c.filename}
                          className="mt-2 max-h-28 rounded-lg border border-line object-contain bg-black/40"
                        />
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>

        {/* Right: Multimodal Ingest & Indexed Documents Catalog */}
        <section className="space-y-5 lg:col-span-5">
          <form onSubmit={handleIngest} className="rounded-2xl border border-line bg-[#141512] p-5 space-y-3.5">
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-bold text-white">
                <Plus size={15} className="text-lime" />
                Ingest Multimodal Asset
              </h2>
              <div className="flex rounded-lg border border-line bg-[#191a17] p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setIngestMode('file')}
                  className={`rounded-md px-2.5 py-1 ${ingestMode === 'file' ? 'bg-lime text-[#141512] font-bold' : 'text-[#aaa]'}`}
                >
                  File / Image
                </button>
                <button
                  type="button"
                  onClick={() => setIngestMode('text')}
                  className={`rounded-md px-2.5 py-1 ${ingestMode === 'text' ? 'bg-lime text-[#141512] font-bold' : 'text-[#aaa]'}`}
                >
                  Text / Code
                </button>
              </div>
            </div>

            {ingestMode === 'file' ? (
              <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed border-[#44463d] bg-[#171815] px-4 py-5 text-center hover:border-lime/50">
                <Upload size={20} className="mb-1.5 text-lime" />
                <span className="text-xs font-medium text-[#e4e4dc]">
                  {selectedFile ? selectedFile.name : 'Drop or choose PDF, DOCX, PPTX, XLSX, CSV, Code, Audio, or Image'}
                </span>
                <span className="mt-1 text-[10px] text-[#787971]">
                  Supports .pdf .docx .pptx .xlsx .csv .py .md .png .jpg .webp .mp3 .wav
                </span>
                <input
                  type="file"
                  accept=".pdf,.docx,.pptx,.xlsx,.xlsm,.csv,.txt,.md,.json,.yaml,.yml,.py,.js,.jsx,.ts,.tsx,.sql,.html,.png,.jpg,.jpeg,.webp,.gif,.bmp,.mp3,.wav,.m4a"
                  onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
                  className="hidden"
                />
              </label>
            ) : (
              <div className="space-y-2.5">
                <input
                  value={textTitle}
                  onChange={(e) => setTextTitle(e.target.value)}
                  placeholder="Filename or title (e.g. specs.md, handler.py)"
                  className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
                <textarea
                  rows={4}
                  value={textBody}
                  onChange={(e) => setTextBody(e.target.value)}
                  placeholder="Paste markdown documentation, meeting notes, transcripts, or source code..."
                  className="w-full rounded-xl border border-line bg-[#1b1c19] p-3 text-xs text-white outline-none focus:border-lime"
                />
              </div>
            )}

            <div className="grid gap-2.5 sm:grid-cols-2">
              <input
                value={caption}
                onChange={(e) => setCaption(e.target.value)}
                placeholder="Optional caption / OCR notes / transcript"
                className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
              <input
                value={collection}
                onChange={(e) => setCollection(e.target.value)}
                placeholder="Collection (default)"
                className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
            </div>

            {ingestMode === 'file' && (
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#c7c7bf]">
                <input
                  type="checkbox"
                  checked={useVision}
                  onChange={(e) => setUseVision(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
                />
                Auto-caption & OCR images with configured Vision Model
              </label>
            )}

            <button
              type="submit"
              disabled={ingesting}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-lime px-4 py-2.5 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
            >
              {ingesting ? <Loader2 size={14} className="animate-spin" /> : <Database size={14} />}
              {ingesting ? 'Indexing...' : 'Index Into Multimodal RAG'}
            </button>
          </form>

          {/* Indexed Documents */}
          <div className="rounded-2xl border border-line bg-[#141512] p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 text-sm font-bold text-white">
                <BookOpen size={15} className="text-lime" />
                Indexed Knowledge ({docs.length})
              </h2>
              <select
                value={filterModality}
                onChange={(e) => setFilterModality(e.target.value)}
                className="rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1 text-[11px] text-white outline-none"
              >
                {MODALITIES.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>

            {docs.length === 0 ? (
              <p className="py-8 text-center text-xs text-[#6f7069]">
                No documents indexed yet. Upload a PDF, spreadsheet, code file, or image above.
              </p>
            ) : (
              <div className="max-h-[420px] space-y-2.5 overflow-y-auto pr-1">
                {docs.map((doc) => (
                  <div key={doc.doc_id} className="rounded-xl border border-line bg-[#171815] p-3 text-xs">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate font-semibold text-white">{doc.filename}</span>
                          <ModalityBadge modality={doc.modality} />
                        </div>
                        <div className="mt-1 font-mono text-[10px] text-[#7e7f76]">
                          {doc.chunk_count} chunk(s) · {doc.embedding?.model || 'local'}
                          {doc.vision_model ? ` · vision:${doc.vision_model}` : ''}
                        </div>
                      </div>
                      <button
                        onClick={() => handleDelete(doc.doc_id)}
                        title="Remove document"
                        className="rounded-lg p-1.5 text-[#8d8e86] hover:bg-red-500/15 hover:text-red-300"
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                    <p className="mt-2 line-clamp-2 text-[11px] text-[#a5a69d]">{doc.preview}</p>
                    {doc.image_data_url && (
                      <img
                        src={doc.image_data_url}
                        alt={doc.filename}
                        className="mt-2 max-h-24 rounded-lg border border-line object-contain bg-black/40"
                      />
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  )
}
