import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'

// Détecter l'environnement : en production, utiliser l'URL relative
const BASE_URL = import.meta.env.PROD 
  ? '' // URL relative en production (même domaine)
  : 'http://127.0.0.1:8000' // URL locale en développement
const CLEAN_TIMEOUT_MS = 120_000

type Report = Record<string, unknown>

const formatSize = (size: number) => `${(size / 1024).toFixed(1)} Ko`

const formatElapsed = (seconds: number) => {
  const minutes = Math.floor(seconds / 60)
  const secs = seconds % 60
  return `${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function App() {
  const [file, setFile] = useState<File | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [report, setReport] = useState<Report | null>(null)
  const [downloadUrl, setDownloadUrl] = useState<string | null>(null)
  const [showReport, setShowReport] = useState(false)
  const [progress, setProgress] = useState(0)
  const [elapsed, setElapsed] = useState(0)

  const progressIntervalRef = useRef<number | null>(null)
  const elapsedIntervalRef = useRef<number | null>(null)
  const abortControllerRef = useRef<AbortController | null>(null)

  const hasReport = useMemo(() => !!report, [report])

  const clearProgressInterval = useCallback(() => {
    if (progressIntervalRef.current) {
      window.clearInterval(progressIntervalRef.current)
      progressIntervalRef.current = null
    }
  }, [])

  const clearElapsedInterval = useCallback(() => {
    if (elapsedIntervalRef.current) {
      window.clearInterval(elapsedIntervalRef.current)
      elapsedIntervalRef.current = null
    }
  }, [])

  useEffect(() => {
    return () => {
      clearProgressInterval()
      clearElapsedInterval()
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [clearProgressInterval, clearElapsedInterval])

  const onFileChange: React.ChangeEventHandler<HTMLInputElement> = useCallback(
    (event) => {
      const selected = event.target.files?.[0] ?? null
      setFile(selected)
      setReport(null)
      setDownloadUrl(null)
      setError(null)
      setShowReport(false)
      setProgress(0)
      setElapsed(0)
    },
    [],
  )

  const startProgress = useCallback(() => {
    clearProgressInterval()
    setProgress(5)
    progressIntervalRef.current = window.setInterval(() => {
      setProgress((prev) => {
        if (prev >= 90) return prev
        const next = prev + Math.random() * 10
        return next >= 90 ? 90 : next
      })
    }, 300)
  }, [clearProgressInterval])

  const startElapsed = useCallback(() => {
    clearElapsedInterval()
    setElapsed(0)
    elapsedIntervalRef.current = window.setInterval(() => {
      setElapsed((prev) => prev + 1)
    }, 1000)
  }, [clearElapsedInterval])

  const completeProgress = useCallback(() => {
    clearProgressInterval()
    clearElapsedInterval()
    setProgress(100)
    setTimeout(() => {
      setProgress(0)
      setElapsed(0)
    }, 600)
  }, [clearProgressInterval, clearElapsedInterval])

  const onSubmit = useCallback(async () => {
    if (!file || loading) return
    if (!file.name.toLowerCase().endsWith('.dxf')) {
      setError('Veuillez sélectionner un fichier .dxf')
      return
    }

    setLoading(true)
    setError(null)
    setReport(null)
    setDownloadUrl(null)
    setShowReport(false)

    startProgress()
    startElapsed()

    const controller = new AbortController()
    abortControllerRef.current = controller
    const timeoutId = window.setTimeout(() => controller.abort(), CLEAN_TIMEOUT_MS)

    try {
      const formData = new FormData()
      formData.append('file', file)

      const response = await fetch(`${BASE_URL}/clean`, {
        method: 'POST',
        body: formData,
        signal: controller.signal,
      })

      if (!response.ok) {
        let message = 'Erreur lors du nettoyage'
        try {
          const text = await response.text()
          if (text) message = text
        } catch {
          // ignore
        }
        throw new Error(message)
      }

      const data = await response.json()
      setReport(data.report ?? null)
      setDownloadUrl(
        data.download_url ? `${BASE_URL}${data.download_url}` : null,
      )
      setShowReport(true)
    } catch (err) {
      let message = 'Erreur inconnue lors du nettoyage'
      if (err instanceof DOMException && err.name === 'AbortError') {
        message = 'Délai dépassé (120 s). Veuillez réessayer plus tard.'
      } else if (err instanceof Error) {
        message = err.message
      }
      setError(message)
    } finally {
      window.clearTimeout(timeoutId)
      abortControllerRef.current = null
      completeProgress()
      setLoading(false)
    }
  }, [file, loading, startProgress, startElapsed, completeProgress])

  return (
    <div className="page">
      <div className="container">
        <header className="header">
          <div>
            <h1>Autonome DXF Cleaner</h1>
            <p>Chargez un fichier .dxf pour le nettoyer via le backend.</p>
          </div>
          <div className="header-links">
            <a className="button ghost" href={`${BASE_URL}/healthz`} target="_blank" rel="noreferrer">
              /healthz
            </a>
            <a className="button ghost" href={`${BASE_URL}/docs`} target="_blank" rel="noreferrer">
              /docs
            </a>
          </div>
        </header>

        <section className="card">
          <h2>Importer un DXF</h2>
          <label className="label" htmlFor="file-input">
            Fichier DXF :
          </label>
          <input
            id="file-input"
            type="file"
            accept=".dxf"
            onChange={onFileChange}
            disabled={loading}
          />

          {file && (
            <p className="file-info">
              Sélectionné : <strong>{file.name}</strong> ({formatSize(file.size)})
            </p>
          )}

          <div className="actions">
            <button
              onClick={onSubmit}
              disabled={!file || loading}
              className="button primary"
            >
              {loading ? 'Nettoyage…' : 'Nettoyer'}
            </button>
          </div>

          <div className="progress">
            <div className="progress-bar" style={{ width: `${progress}%` }} />
          </div>

          {loading && (
            <p className="elapsed">Temps écoulé {formatElapsed(elapsed)}</p>
          )}

          {error && <div className="error-banner">{error}</div>}
        </section>

        <section className="card">
          <h2>Résultats</h2>
          <p>
            Statut :{' '}
            <strong>
              {loading
                ? 'En cours…'
                : downloadUrl
                  ? 'Terminé'
                  : 'En attente'}
            </strong>
          </p>

          {downloadUrl && (
            <p>
              <a className="button" href={downloadUrl} target="_blank" rel="noreferrer">
                Télécharger DXF propre
              </a>
            </p>
          )}

          {hasReport && (
            <button
              className="button secondary"
              onClick={() => setShowReport((value) => !value)}
            >
              {showReport ? 'Masquer le rapport' : 'Afficher le rapport'}
            </button>
          )}

          {showReport && report && (
            <pre className="report">{JSON.stringify(report, null, 2)}</pre>
          )}
        </section>
      </div>
    </div>
  )
}

export default App
