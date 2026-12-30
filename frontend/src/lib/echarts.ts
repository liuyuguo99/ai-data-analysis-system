// ECharts 薄封装：统一引入入口，供问数结果图表（柱/折线/饼/指标卡）与体检概览图复用
import * as echarts from 'echarts'

export type EChartsOption = echarts.EChartsOption

export function initChart(el: HTMLElement): echarts.ECharts {
  return echarts.init(el)
}

export { echarts }
