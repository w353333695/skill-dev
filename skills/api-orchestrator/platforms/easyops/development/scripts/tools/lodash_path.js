'use strict';
/**
 * lodash_path.js —— 给需要 lodash 的开发侧脚本统一提供加载入口。
 *
 * 查找顺序：环境变量 LODASH_PATH → 当前目录能 require 到的 lodash → NODE_PATH → 几个已知位置。
 * 都没有时给出安装办法，不静默失败。
 *
 * 用法: const _ = require('./lodash_path')();
 */
module.exports = function loadLodash() {
  const path = require('path');
  const candidates = [
    process.env.LODASH_PATH,
    'lodash',
    path.join(require('os').homedir(), '.local/share/pagecraft/doc-convert/node/node_modules/lodash'),
    '/app/home/.local/share/pagecraft/doc-convert/node/node_modules/lodash',
  ].filter(Boolean);
  for (const c of candidates) {
    try {
      return require(c);
    } catch (e) {
      /* 继续找下一个 */
    }
  }
  throw new Error(
    '找不到 lodash。任选一种：npm i -g lodash 并设 NODE_PATH=$(npm root -g)；' +
    '或把 LODASH_PATH 指向 lodash 目录/文件；或在本目录 npm i lodash');
};
