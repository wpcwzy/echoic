import { theme as antdTheme } from 'antd'
import type { ThemeConfig } from 'antd'
import type { Insight, RecordingStatus, UserRole } from './types'
import type { ResolvedTheme } from './store/theme'

/**
 * Ant Design theme — light & dark variants.
 * Custom CSS lives in styles/global.css + styles/app.css and is driven by the
 * same `[data-theme]` attribute so both layers stay in sync.
 */

const BASE_TOKEN = {
  colorPrimary: '#1677ff',
  borderRadius: 10,
  borderRadiusLG: 14,
  borderRadiusSM: 8,
  fontSize: 14,
  controlHeight: 34,
  controlHeightLG: 40,
  fontFamily:
    '"Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif',
}

const LIGHT_TOKEN: ThemeConfig['token'] = {
  ...BASE_TOKEN,
  colorBgLayout: '#f5f6f7',
  colorBgContainer: '#ffffff',
  colorBgElevated: '#ffffff',
  colorBorderSecondary: '#eceef1',
  colorBorder: '#e3e5e8',
  colorText: '#1f2329',
  colorTextSecondary: '#646a73',
  colorTextTertiary: '#8f959e',
  boxShadowSecondary: '0 6px 24px rgba(31, 35, 41, 0.08)',
}

const DARK_TOKEN: ThemeConfig['token'] = {
  ...BASE_TOKEN,
  colorPrimary: '#4096ff',
  colorInfo: '#4096ff',
  colorBgLayout: '#0f1115',
  colorBgContainer: '#1a1d23',
  colorBgElevated: '#21242b',
  colorBorderSecondary: '#2a2e36',
  colorBorder: '#333842',
  colorText: 'rgba(255, 255, 255, 0.88)',
  colorTextSecondary: 'rgba(255, 255, 255, 0.64)',
  colorTextTertiary: 'rgba(255, 255, 255, 0.44)',
  colorTextQuaternary: 'rgba(255, 255, 255, 0.28)',
  colorFillSecondary: 'rgba(255, 255, 255, 0.08)',
  colorFillTertiary: 'rgba(255, 255, 255, 0.05)',
  colorFillQuaternary: 'rgba(255, 255, 255, 0.03)',
  boxShadowSecondary: '0 8px 28px rgba(0, 0, 0, 0.45)',
}

function componentTokens(resolved: ResolvedTheme): ThemeConfig['components'] {
  const dark = resolved === 'dark'
  return {
    Button: {
      fontWeight: 500,
      primaryShadow: 'none',
      defaultShadow: 'none',
      dangerShadow: 'none',
    },
    Tabs: {
      inkBarColor: dark ? '#4096ff' : '#1677ff',
      itemColor: dark ? 'rgba(255,255,255,0.64)' : '#646a73',
      itemSelectedColor: dark ? 'rgba(255,255,255,0.88)' : '#1f2329',
      itemHoverColor: dark ? '#ffffff' : '#1f2329',
      horizontalItemGutter: 28,
      titleFontSize: 14,
    },
    Segmented: {
      trackBg: dark ? 'rgba(255,255,255,0.06)' : '#f0f1f3',
      itemSelectedBg: dark ? 'rgba(255,255,255,0.14)' : '#ffffff',
      itemColor: dark ? 'rgba(255,255,255,0.64)' : '#646a73',
      itemSelectedColor: dark ? 'rgba(255,255,255,0.92)' : '#1f2329',
    },
    Input: {
      activeShadow: dark ? '0 0 0 3px rgba(64, 150, 255, 0.24)' : '0 0 0 3px rgba(22, 119, 255, 0.10)',
    },
    Modal: {
      titleFontSize: 16,
    },
  }
}

/** Builds the AntD ThemeConfig for the resolved theme (light/dark algorithms). */
export function buildAntdTheme(resolved: ResolvedTheme): ThemeConfig {
  return {
    algorithm: resolved === 'dark' ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
    token: resolved === 'dark' ? DARK_TOKEN : LIGHT_TOKEN,
    components: componentTokens(resolved),
  }
}

/** Light theme config kept for backwards compatibility / non-themed contexts. */
export const theme: ThemeConfig = {
  token: LIGHT_TOKEN,
  components: componentTokens('light'),
}

export const speakerPalette = [
  '#5B8FF9',
  '#5AD8A6',
  '#F6BD16',
  '#E8684A',
  '#6DC8EC',
  '#9270CA',
  '#FF9D4D',
  '#269A99',
]

export interface StatusMeta {
  label: string
  color: string
  bg: string
  dot: string
}

export const statusMeta: Record<RecordingStatus, StatusMeta> = {
  uploaded: { label: '已上传', color: '#646a73', bg: '#f2f3f5', dot: '#8f959e' },
  queued: { label: '排队中', color: '#ad6800', bg: '#fff7e6', dot: '#faad14' },
  processing: { label: '处理中', color: '#1677ff', bg: '#eaf2fe', dot: '#1677ff' },
  ready: { label: '已完成', color: '#0f7b4d', bg: '#e9f7ef', dot: '#22c55e' },
  failed: { label: '处理失败', color: '#cf1322', bg: '#fff1f0', dot: '#ff4d4f' },
  cancelled: { label: '已取消', color: '#646a73', bg: '#f2f3f5', dot: '#8f959e' },
}

export const stageLabel: Record<string, string> = {
  downloading: '下载媒体',
  preparing: '解析媒体',
  transcribing: '语音转写',
  analyzing: 'AI 分析',
  embedding: '构建索引',
  finalizing: '收尾',
  done: '完成',
  failed: '失败',
}

export const stageHint: Record<string, string> = {
  downloading: '正在从链接下载音视频文件，长视频或站点限速时需要一些时间…',
  preparing: '正在解析媒体、提取音频；视频会生成浏览器兼容的 H.264/AAC 播放版本，长视频需要一些时间…',
  transcribing: '正在识别说话人并生成逐字稿，长录音需要一些时间…',
  analyzing: '正在生成 AI 纪要、观点树、章节与关键洞察…',
  embedding: '正在构建语义索引，之后即可进行 AI 问答…',
  finalizing: '正在保存处理结果…',
  done: '处理完成',
  failed: '处理遇到问题',
}

export interface CategoryMeta {
  label: string
  color: string
  bg: string
  icon: string
}

export const categoryMeta: Record<Insight['category'], CategoryMeta> = {
  decision: { label: '决策', color: '#0958d9', bg: '#e8f1fe', icon: '✓' },
  risk: { label: '风险', color: '#cf1322', bg: '#fff1f0', icon: '!' },
  insight: { label: '洞察', color: '#722ed1', bg: '#f5edff', icon: '✦' },
  opportunity: { label: '机会', color: '#0f7b4d', bg: '#e9f7ef', icon: '↗' },
}

export const analysisKindLabel: Record<string, string> = {
  summary: 'AI 纪要',
  chapters: '章节',
  viewpoint_tree: '观点树',
  insights: '关键洞察',
  action_items: '待办事项',
  suggested_questions: '猜你想问',
  keywords: '关键词',
}

export const roleMeta: Record<UserRole, { label: string; color: string }> = {
  admin: { label: '管理员', color: 'blue' },
  member: { label: '成员', color: 'default' },
}
