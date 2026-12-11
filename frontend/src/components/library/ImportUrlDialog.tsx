import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Skeleton, Switch, Tag, Tooltip } from 'antd'
import type { InputRef } from 'antd'
import {
  ClockCircleOutlined,
  DownloadOutlined,
  LinkOutlined,
  UserOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { useImportRecordingFromUrl, usePreviewUrlImport, useSystemFeatures } from '../../api/queries'
import type { UrlImportPreview } from '../../types'
import { formatMs } from '../../utils/format'
import { toast } from '../../utils/toast'

interface ImportUrlDialogProps {
  open: boolean
  onClose: () => void
}

const PROVIDER_LABELS: Record<string, string> = {
  direct: '直链媒体',
  youtube: 'YouTube',
  bilibili: '哔哩哔哩',
  'yt-dlp': '站点链接',
  generic: '站点链接',
  vimeo: 'Vimeo',
  soundcloud: 'SoundCloud',
  x: 'X / Twitter',
  tiktok: 'TikTok',
}

function providerLabel(provider?: string): string {
  if (!provider) return '链接'
  return PROVIDER_LABELS[provider] ?? provider
}

function isHttpUrl(value: string): boolean {
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

function previewErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return '管理员已关闭链接导入功能。'
    if (error.status === 503) return error.message || '服务器未安装 yt-dlp，暂时无法解析该站点链接。'
    if (error.status === 400) return error.message || '无法解析该链接，请检查是否为有效的音视频页面或文件地址。'
    return error.message || '解析失败，请稍后重试。'
  }
  return error instanceof Error && error.message ? error.message : '解析失败，请稍后重试。'
}

function importErrorMessage(error: unknown, maxMb: number): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return '管理员已关闭链接导入功能，请联系管理员开启。'
    if (error.status === 503) return error.message || '服务器未安装 yt-dlp，暂时无法导入该站点链接。'
    if (error.status === 413) return error.message || `文件超过大小限制（${maxMb} MB），请换一个更小的链接。`
    if (error.status === 400) return error.message || '链接无效或不受支持，仅支持 http/https 链接。'
    return error.message || '导入失败，请稍后重试。'
  }
  return error instanceof Error && error.message ? error.message : '导入失败，请稍后重试。'
}

/**
 * “从链接导入” dialog: paste a direct media URL or a YouTube/Bilibili/other
 * yt-dlp supported page URL, preview its metadata, then queue a server-side
 * download. The API returns immediately with stage=downloading.
 */
export function ImportUrlDialog({ open, onClose }: ImportUrlDialogProps) {
  const navigate = useNavigate()
  const featuresQuery = useSystemFeatures(open)
  const previewMutation = usePreviewUrlImport()
  const importMutation = useImportRecordingFromUrl()

  const [url, setUrl] = useState('')
  const [title, setTitle] = useState('')
  const [audioOnly, setAudioOnly] = useState(false)
  const [preview, setPreview] = useState<UrlImportPreview | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [thumbnailError, setThumbnailError] = useState(false)

  const urlInputRef = useRef<InputRef>(null)
  const requestRef = useRef(0)
  const lastRequestedRef = useRef('')
  const titleTouchedRef = useRef(false)

  const urlImportFeature = featuresQuery.data?.url_import
  const importEnabled = urlImportFeature?.enabled !== false
  const ytdlpAvailable = urlImportFeature?.ytdlp_available !== false
  const maxMb = urlImportFeature?.max_mb ?? 2048

  // Reset all transient state whenever the dialog is opened.
  useEffect(() => {
    if (!open) return
    requestRef.current += 1
    lastRequestedRef.current = ''
    titleTouchedRef.current = false
    setUrl('')
    setTitle('')
    setAudioOnly(false)
    setPreview(null)
    setPreviewError(null)
    setPreviewLoading(false)
    setSubmitError(null)
    setThumbnailError(false)
  }, [open])

  const requestPreview = (rawUrl: string) => {
    const trimmed = rawUrl.trim()
    if (!isHttpUrl(trimmed)) {
      setPreview(null)
      setPreviewError('请输入有效的 http/https 链接')
      return
    }
    const requestId = ++requestRef.current
    lastRequestedRef.current = trimmed
    setPreviewLoading(true)
    setPreviewError(null)
    setSubmitError(null)
    previewMutation.mutate(
      { url: trimmed, audio_only: audioOnly },
      {
        onSuccess: (data) => {
          if (requestId !== requestRef.current) return
          setPreview(data)
          setThumbnailError(false)
          if (!titleTouchedRef.current) setTitle(data.title || '')
        },
        onError: (error) => {
          if (requestId !== requestRef.current) return
          setPreview(null)
          setPreviewError(previewErrorMessage(error))
        },
        onSettled: () => {
          if (requestId === requestRef.current) setPreviewLoading(false)
        },
      },
    )
  }

  // Debounced auto-preview on typing/paste; stale responses are ignored and
  // the pending timer is cleared when the URL changes.
  useEffect(() => {
    if (!open || !importEnabled) return
    const trimmed = url.trim()
    if (!isHttpUrl(trimmed)) {
      setPreview(null)
      setPreviewError(null)
      return
    }
    if (lastRequestedRef.current === trimmed) return
    if (preview && preview.url !== trimmed) {
      setPreview(null)
      setThumbnailError(false)
    }
    const timer = window.setTimeout(() => requestPreview(trimmed), 650)
    return () => {
      window.clearTimeout(timer)
      requestRef.current += 1
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, open, importEnabled])

  const handlePreviewClick = () => {
    requestPreview(url)
  }

  const canSubmit = importEnabled && isHttpUrl(url.trim()) && !importMutation.isPending
  // Direct file URLs are downloaded as-is, so the audio-only switch only makes
  // sense for site links (and only when the provider supports audio extraction).
  const showAudioOnly = !preview || (!preview.direct && preview.audio_only_supported)

  const handleSubmit = () => {
    setSubmitError(null)
    const trimmed = url.trim()
    if (!isHttpUrl(trimmed)) {
      setSubmitError('请输入有效的 http/https 链接')
      return
    }
    importMutation.mutate(
      {
        url: trimmed,
        title: title.trim() || null,
        audio_only: showAudioOnly ? audioOnly : false,
      },
      {
        onSuccess: (recording) => {
          toast.success('已开始从链接导入，正在下载媒体…')
          onClose()
          navigate(`/r/${recording.id}`)
        },
        onError: (error) => {
          setSubmitError(importErrorMessage(error, maxMb))
          if (error instanceof ApiError && error.status === 403) void featuresQuery.refetch()
        },
      },
    )
  }

  return (
    <Modal
      open={open}
      title={
        <span className="import-dialog__title">
          <LinkOutlined /> 从链接导入
        </span>
      }
      onCancel={onClose}
      width={580}
      destroyOnClose
      afterOpenChange={(visible) => {
        if (visible) window.setTimeout(() => urlInputRef.current?.focus(), 60)
      }}
      maskClosable={!importMutation.isPending}
      keyboard={!importMutation.isPending}
      footer={
        importEnabled
          ? [
              <Button key="cancel" onClick={onClose} disabled={importMutation.isPending}>
                取消
              </Button>,
              <Button
                key="submit"
                type="primary"
                icon={<DownloadOutlined />}
                loading={importMutation.isPending}
                disabled={!canSubmit}
                onClick={handleSubmit}
              >
                开始导入
              </Button>,
            ]
          : [
              <Button key="close" onClick={onClose}>
                关闭
              </Button>,
            ]
      }
    >
      {!importEnabled ? (
        <Alert
          type="warning"
          showIcon
          message="管理员已关闭链接导入"
          description="当前服务器未开启从链接导入功能（ECHOIC_URL_IMPORT_ENABLED=false），如需使用请联系管理员。"
        />
      ) : (
        <div className="import-dialog">
          <p className="import-dialog__desc">
            粘贴音视频直链，或 YouTube、Bilibili 等站点页面链接，服务器会下载媒体并自动转写、生成 AI 纪要。
          </p>

          {!ytdlpAvailable && (
            <Alert
              type="info"
              showIcon
              message="站点链接暂不可用"
              description="服务器未安装 yt-dlp，当前仅支持直链音视频文件（如 .mp3、.m4a、.mp4 链接）。"
              style={{ marginBottom: 14 }}
            />
          )}

          <div className="import-field">
            <label className="import-field__label" htmlFor="import-url-input">
              链接地址
            </label>
            <div className="import-url-row">
              <Input
                id="import-url-input"
                ref={urlInputRef}
                autoFocus
                allowClear
                prefix={<LinkOutlined className="muted-icon" />}
                placeholder="https://example.com/meeting.mp3 或 https://www.bilibili.com/video/…"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                onPressEnter={() => (preview ? handleSubmit() : handlePreviewClick())}
                onBlur={() => {
                  if (url.trim() && lastRequestedRef.current !== url.trim()) handlePreviewClick()
                }}
              />
              <Button loading={previewLoading} disabled={!url.trim()} onClick={handlePreviewClick}>
                解析链接
              </Button>
            </div>
            <div className="import-field__hint">
              支持直链音视频文件与 yt-dlp 支持的站点（YouTube、Bilibili、Vimeo、SoundCloud 等）；单文件不超过{' '}
              {maxMb} MB。
            </div>
          </div>

          {previewLoading && (
            <div className="import-preview import-preview--loading">
              <Skeleton active paragraph={{ rows: 2 }} title={false} />
            </div>
          )}

          {!previewLoading && previewError && (
            <Alert
              type="warning"
              showIcon
              message="链接解析失败"
              description={previewError}
              className="import-preview-error"
            />
          )}

          {!previewLoading && preview && (
            <div className="import-preview">
              {preview.thumbnail && !thumbnailError && (
                <img
                  className="import-preview__thumb"
                  src={preview.thumbnail}
                  alt="链接预览图"
                  loading="lazy"
                  referrerPolicy="no-referrer"
                  onError={() => setThumbnailError(true)}
                />
              )}
              <div className="import-preview__body">
                <div className="import-preview__head">
                  <Tag color={preview.direct ? 'green' : 'blue'} style={{ marginInlineEnd: 0 }}>
                    {providerLabel(preview.provider)}
                  </Tag>
                  {preview.direct && <Tag style={{ marginInlineEnd: 0 }}>直链</Tag>}
                  <span className="import-preview__title" title={preview.title || preview.url}>
                    {preview.title || preview.url}
                  </span>
                </div>
                <div className="import-preview__meta">
                  {preview.uploader && (
                    <span>
                      <UserOutlined /> {preview.uploader}
                    </span>
                  )}
                  {preview.duration_ms > 0 && (
                    <span>
                      <ClockCircleOutlined /> {formatMs(preview.duration_ms)}
                    </span>
                  )}
                  {preview.direct && <span>直链文件将按原格式下载</span>}
                </div>
                {preview.warning && (
                  <div className="import-preview__warning">
                    <WarningOutlined /> {preview.warning}
                  </div>
                )}
              </div>
            </div>
          )}

          <div className="import-field">
            <label className="import-field__label" htmlFor="import-title-input">
              标题（可选）
            </label>
            <Input
              id="import-title-input"
              allowClear
              placeholder="留空则使用解析到的标题"
              value={title}
              maxLength={255}
              onChange={(event) => {
                titleTouchedRef.current = true
                setTitle(event.target.value)
              }}
            />
          </div>

          {showAudioOnly && (
            <div className="import-switch-row">
              <div>
                <div className="import-switch-row__label">仅下载音频</div>
                <div className="import-switch-row__hint">
                  {preview?.direct
                    ? '直链文件将按原格式下载'
                    : '适合播客、音乐或只需要转写的视频，可显著减小下载体积'}
                </div>
              </div>
              <Switch checked={audioOnly} onChange={setAudioOnly} />
            </div>
          )}

          {submitError && (
            <Alert
              type="error"
              showIcon
              message={submitError}
              className="import-submit-error"
              closable
              onClose={() => setSubmitError(null)}
            />
          )}

          <div className="import-dialog__note">
            <Tooltip title="下载在后台进行，可离开此页面；处理进度可在录音详情中查看。">
              <span>导入后会自动进入下载、转写与 AI 分析队列。</span>
            </Tooltip>
          </div>
        </div>
      )}
    </Modal>
  )
}
