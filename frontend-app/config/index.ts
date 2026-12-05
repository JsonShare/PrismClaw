import { defineConfig, type UserConfigExport } from '@tarojs/cli'

import devConfig from './dev'
import prodConfig from './prod'

export default defineConfig<'webpack5'>(async (merge) => {
  const baseConfig: UserConfigExport<'webpack5'> = {
    projectName: 'prismclaw-taro',
    designWidth: 390,
    deviceRatio: {
      390: 750 / 390,
      750: 1
    },
    sourceRoot: 'src',
    outputRoot: `dist/${process.env.TARO_ENV || 'h5'}`,
    defineConstants: {},
    copy: {
      patterns: [],
      options: {}
    },
    framework: 'react',
    compiler: {
      type: 'webpack5',
      prebundle: { enable: false }
    },
    cache: {
      enable: false
    },
    mini: {
      postcss: {
        pxtransform: { enable: true },
        cssModules: { enable: false }
      }
    },
    h5: {
      publicPath: process.env.TARO_PUBLIC_PATH || '/',
      staticDirectory: 'static',
      // 显式声明 hash 路由（与 Taro 缺省值一致）：H5 由 App WebView / 扫码入口访问，
      // 不需要可读 URL，hash 可免掉「刷新 404」与反代改写路径的整类问题。
      // 若改 'browser'（history），必须同时给 basename: '/m'，否则 /m/ 子路径下解析错位。
      router: { mode: 'hash' },
      // 本地联调：H5 与后端同源部署时无需代理；开发服务器把 /api
      // （含 /api/ws WebSocket 升级）转发到本机后端，避免跨域。
      devServer: {
        proxy: {
          '/api': {
            target: 'http://127.0.0.1:8000',
            changeOrigin: true,
            ws: true
          }
        }
      },
      output: {
        filename: 'js/[name].[hash:8].js',
        chunkFilename: 'js/[name].[chunkhash:8].js'
      },
      miniCssExtractPluginOption: {
        ignoreOrder: true
      },
      postcss: {
        // H5 端保留 CSS px（原型的 390 设计稿 1:1），不做 rem 缩放
        pxtransform: { enable: false },
        autoprefixer: { enable: true },
        cssModules: { enable: false }
      }
    }
  }

  if (process.env.NODE_ENV === 'development') {
    return merge({}, baseConfig, devConfig)
  }
  return merge({}, baseConfig, prodConfig)
})
