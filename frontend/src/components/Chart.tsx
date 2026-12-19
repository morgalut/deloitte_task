import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { init, use as register, type EChartsCoreOption } from 'echarts/core'
import { SVGRenderer } from 'echarts/renderers'
import { useEffect, useRef } from 'react'
import { formatValue, NOT_AVAILABLE, toNumber } from '../format'
import type { Cell, ChartSpec, Table } from '../types'

register([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, SVGRenderer])

const MAX_BARS = 20
const LABELLED_BARS = 12

function buildOption(spec: ChartSpec, table: Table, style: CSSStyleDeclaration, width: number): EChartsCoreOption {
  const color = (name: string) => style.getPropertyValue(`--${name}`).trim()
  const text = { color: color('text'), fontFamily: style.fontFamily, fontSize: 12 }
  const label = (key: string) => table.columns.find((c) => c.key === key)?.label ?? key
  const format = (value: unknown) => formatValue(toNumber(value as Cell), spec.kind)

  // Ticks are round numbers: 20% rather than 20.0%.
  const tick = (value: number) => format(value).replace('.0%', '%')

  const bar = spec.type === 'bar'
  const several = spec.y.length > 1
  const labelled = bar && !several && table.rows.length <= LABELLED_BARS

  const categories = {
    type: 'category',
    data: table.rows.map((row) => formatValue(row[spec.x], 'text')),
    // Horizontal bars read from the top, in the table's order.
    inverse: bar,
    axisTick: { show: false },
    axisLine: { lineStyle: { color: color('control-border') } },
    axisLabel: { ...text, ...(bar ? { width: Math.min(260, width * 0.4), overflow: 'truncate', interval: 0 } : {}) },
  }
  const values = {
    type: 'value',
    // With a value on every bar, the axis would only repeat them.
    axisLabel: { ...text, color: color('muted'), show: !labelled, hideOverlap: true, formatter: tick },
    splitLine: { show: !labelled, lineStyle: { color: color('border') } },
    splitNumber: 4,
  }

  return {
    animation: false,
    color: [color('series-1'), color('series-2'), color('series-3')],
    textStyle: text,
    grid: { left: 0, right: labelled ? 56 : 16, top: several ? 32 : 8, bottom: 0, containLabel: true },
    legend: several ? { left: 0, top: 0, itemWidth: 12, itemHeight: 12, textStyle: text } : undefined,
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: bar ? 'shadow' : 'line' },
      // Draws text as SVG instead of building HTML from data.
      renderMode: 'richText',
      confine: true,
      backgroundColor: color('surface'),
      borderColor: color('control-border'),
      textStyle: text,
      valueFormatter: (value: unknown) => (toNumber(value as Cell) === null ? NOT_AVAILABLE : format(value)),
    },
    xAxis: bar ? values : categories,
    yAxis: bar ? categories : values,
    series: spec.y.map((key) => ({
      name: label(key),
      type: spec.type,
      data: table.rows.map((row) => toNumber(row[key])),
      ...(bar
        ? { barMaxWidth: 18, barGap: '12%', itemStyle: { borderRadius: [0, 3, 3, 0] } }
        : { lineStyle: { width: 2 }, symbolSize: 8, connectNulls: false }),
      label: { ...text, show: labelled, position: 'right', formatter: (p: { value: unknown }) => format(p.value) },
    })),
  }
}

interface Props {
  spec: ChartSpec
  table: Table
  tableTitleId: string
}

export default function Chart({ spec, table, tableTitleId }: Props) {
  const box = useRef<HTMLDivElement>(null)
  const rows = spec.type === 'bar' ? table.rows.slice(0, MAX_BARS) : table.rows
  // A line chart may split one series into parts (actual, then forecast): a row is missing only if no line has it.
  const absent = (row: Table['rows'][number]) => (key: string) => toNumber(row[key]) === null
  const missing = rows.filter((row) =>
    spec.type === 'line' ? spec.y.every(absent(row)) : spec.y.some(absent(row)),
  ).length
  const height = spec.type === 'bar' ? rows.length * (12 + 20 * spec.y.length) + (spec.y.length > 1 ? 60 : 36) : 260

  useEffect(() => {
    const element = box.current
    if (!element) return
    const chart = init(element, null, { renderer: 'svg' })
    const draw = () => chart.setOption(buildOption(spec, { ...table, rows }, getComputedStyle(element), element.clientWidth), true)
    draw()
    const resize = new ResizeObserver(() => {
      chart.resize()
      draw()
    })
    resize.observe(element)
    const dark = window.matchMedia('(prefers-color-scheme: dark)')
    dark.addEventListener('change', draw)
    return () => {
      dark.removeEventListener('change', draw)
      resize.disconnect()
      chart.dispose()
    }
    // `rows` is derived from `table`.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [spec, table])

  return (
    <section>
      <h3>{spec.title}</h3>
      <div
        ref={box}
        className="chart"
        style={{ height }}
        role="img"
        aria-label={`Chart: ${spec.title}. The table below has the same values.`}
        aria-describedby={tableTitleId}
      />
      {rows.length < table.rows.length && (
        <p className="muted small">
          The chart shows the first {rows.length} of {table.rows.length} rows. The table has all of them.
        </p>
      )}
      {missing > 0 && (
        <p className="muted small">
          {missing === 1 ? '1 row has' : `${missing} rows have`} a value that is not available and not drawn.
        </p>
      )}
    </section>
  )
}
