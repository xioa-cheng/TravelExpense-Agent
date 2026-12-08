/**
 * Tailwind 主题映射层。
 *
 * 唯一来源是 `src/index.css` 的 `:root` 变量（视觉规范 §2.2）。这里只做「变量名 → 类名」
 * 的转译，**不重复写颜色字面量**：所有色值都写成 `var(--xxx)`，组件里出现裸 hex 即违规
 * （视觉规范 §9-1）。改色只改 index.css 一处。
 *
 * 命名说明：文本层级在 CSS 里叫 `--text-*`，Tailwind 分组叫 `ink`（`text-ink-primary`）。
 * 不直接叫 `text` 是因为 Tailwind 的 `text-` 前缀同时承担字号，`text-text-primary`
 * 这种类名会让人分不清是字号还是颜色。语义与 §2.2 一一对应，无视觉偏差。
 *
 * @type {import('tailwindcss').Config}
 */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        /* 表面层级（4 层） */
        page: 'var(--bg-page)',
        surface: {
          DEFAULT: 'var(--bg-surface)',
          2: 'var(--bg-surface-2)',
        },
        sunken: 'var(--bg-sunken)',
        hover: 'var(--bg-hover)',
        paper: 'var(--bg-paper)',

        /* 分隔线 */
        line: {
          subtle: 'var(--border-subtle)',
          DEFAULT: 'var(--border-default)',
          strong: 'var(--border-strong)',
          /* 时间线专用：已过节点实心 / 未到节点描边 */
          track: 'var(--timeline-past)',
          upcoming: 'var(--timeline-upcoming)',
        },

        /* 文本层级 */
        ink: {
          primary: 'var(--text-primary)',
          secondary: 'var(--text-secondary)',
          tertiary: 'var(--text-tertiary)',
          disabled: 'var(--text-disabled)',
          inverse: 'var(--text-inverse)',
        },

        /* 7 个业务状态（仅供徽章 / 行条 / 时间线节点，禁止用于按钮） */
        status: {
          declared: 'var(--status-declared)',
          verified: 'var(--status-verified)',
          'pending-proj': 'var(--status-pending-proj)',
          'pending-approve': 'var(--status-pending-approve)',
          paused: 'var(--status-paused)',
          'awaiting-pay': 'var(--status-awaiting-pay)',
          paid: 'var(--status-paid)',
          'paid-bg': 'var(--status-paid-bg)',
          'paid-border': 'var(--status-paid-border)',
        },

        /* 强调色：只给 CTA / 当前选中 / 关键指标（禁止用于徽章） */
        accent: {
          DEFAULT: 'var(--accent)',
          hover: 'var(--accent-hover)',
          active: 'var(--accent-active)',
          wash: 'var(--accent-wash)',
        },

        /* 语义反馈色：与状态色值同源但语义分离，禁止互相引用 */
        feedback: {
          success: 'var(--feedback-success)',
          warning: 'var(--feedback-warning)',
          danger: 'var(--feedback-danger)',
          info: 'var(--feedback-info)',
          'danger-bg': 'var(--feedback-danger-bg)',
          'warn-bg': 'var(--feedback-warn-bg)',
        },

        /* 风险档位（作答面板风险条 / 行内错误条） */
        risk: {
          'low-bg': 'var(--risk-low-bg)',
          'low-fg': 'var(--risk-low-fg)',
          'low-bar': 'var(--risk-low-bar)',
          'mid-bg': 'var(--risk-mid-bg)',
          'mid-fg': 'var(--risk-mid-fg)',
          'mid-bar': 'var(--risk-mid-bar)',
          'high-bg': 'var(--risk-high-bg)',
          'high-fg': 'var(--risk-high-fg)',
          'high-bar': 'var(--risk-high-bar)',
        },

        /* 证据高亮（<mark>） */
        mark: {
          bg: 'var(--mark-bg)',
          text: 'var(--mark-text)',
        },

        /* 条款卡竖条：采纳 = bronze，仅命中 = 灰 */
        evidence: {
          adopted: 'var(--evidence-adopted)',
          only: 'var(--evidence-hit-only)',
        },

        /* 时间线 note / 判据块的引文竖条 */
        quote: {
          bar: 'var(--quote-bar)',
        },
      },

      fontFamily: {
        sans: 'var(--font-sans)',
        mono: 'var(--font-mono)',
      },

      /* 字号阶梯（视觉 §3.3）：只允许这 8 档，禁止 text-[17px] 这类自造值 */
      fontSize: {
        title: ['26px', { lineHeight: '36px', fontWeight: '700' }],
        heading: ['19px', { lineHeight: '28px', fontWeight: '700' }],
        subhead: ['15px', { lineHeight: '24px', fontWeight: '700' }],
        body: ['14px', { lineHeight: '24px', fontWeight: '400' }],
        caption: ['13px', { lineHeight: '21px', fontWeight: '400' }],
        micro: ['12px', { lineHeight: '18px', fontWeight: '700' }],
        /* 特例 token：显式命名，避免被当普通阶梯使用 */
        metric: ['24px', { lineHeight: '32px', fontWeight: '700' }],
        mono: ['12px', { lineHeight: '18px', fontWeight: '400' }],
      },

      /* 圆角只有三档，最大 4px（视觉 §4.3）。覆盖默认值，杜绝 rounded-lg 溜进来 */
      borderRadius: {
        none: '0',
        sm: '2px',
        DEFAULT: '4px',
        md: '4px',
      },

      /* 全站唯一允许的投影：下拉浮层与 toast（视觉 §4.4） */
      boxShadow: {
        pop: 'var(--shadow-pop)',
      },

      /* 布局尺寸（视觉 §4.2 / ux §2.1）：只收文档给定值 */
      spacing: {
        topbar: '48px',
        row: '44px',
        'row-todo': '56px',
        page: '32px',
      },

      maxWidth: {
        content: '1440px', // 内容最大宽度
        prose: '640px', // 正文最大行宽
      },

      /* 详情页三栏栅格：280/1fr/400（≥1600）与 240/1fr/360（1280~1599），见 ux §2.1 */
      gridTemplateColumns: {
        detail: '280px minmax(0,1fr) 400px',
        'detail-l': '240px minmax(0,1fr) 360px',
      },
    },
  },
  plugins: [],
}
