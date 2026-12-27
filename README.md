# 私有 3D VR 全景云平台（vr-cloud-platform）

彻底脱离 720云前端限制的自有 VR 全景云平台：基于 **Marzipano 0.10.2**（MIT 开源 3D 引擎）+ **Python 3.12 标准库** + **SQLite** + **Pillow**。零广告、零外部水印、无会员限制，内置以下核心能力：

- **720云链接一键导入转存**：管理台粘贴任意 `https://www.720yun.com/t/...` 链接，后台自动破解 EdgeOne 防盗链、抓取立方体画面（极速 `mobile_*` / 超清 `l3` 拼接）、自动切片、同步场景视角/电子沙盘/背景音乐与全部热点，实时显示导入进度。
- **3D 可视化热点编辑器**：点击 3D 画面任意部件新增标注或场景跳转箭头、拖拽圆点微调坐标、编辑 ATA 章节号与检查说明、上传部件特写照片、上传 2:1 全景图自动切片、保存初始视角。
- **机务实训考核模式**：支持单场景 / 全项目随机抽题、强制隐藏全部部件标签（含悬停提示）、每题 3 次点击机会、错点反馈、答错或跳过自动旋转高亮正确答案、服务端重算百分制成绩单存档、管理台按项目筛选及导出 UTF-8 BOM CSV 成绩单。
- **开箱即用**：仓库内置干净种子文件 `data/seed_737ng.json` 与 737NG 轮舱 6 场景瓦片（756 张），任意电脑克隆或 Docker 启动时自动初始化数据库，无需手工迁移。

## 快速启动（本地 / 任意电脑）

```bash
git clone https://github.com/tzwdj01/vr-cloud-platform.git
cd vr-cloud-platform
pip install Pillow
python server.py --host 127.0.0.1 --port 8800
```

Windows 也可直接双击 `start.bat` 或执行 `.\start.ps1`。

- **管理控制台**：`http://127.0.0.1:8800/admin`
- **3D 可视化热点编辑器**：`http://127.0.0.1:8800/editor/737ng-wheelwell`
- **纯净学员浏览端（含实训考核）**：`http://127.0.0.1:8800/viewer/737ng-wheelwell`

## 默认账户

| 用户名 | 初始密码 | 角色 | 权限 |
| --- | --- | --- | --- |
| `admin` | `Admin@737NG` | `admin` | 全部管理、导入、编辑、考核导出、账户与审计日志 |
| `instructor` | `Teach@737NG` | `editor` | 项目管理、720云导入、3D 热点编辑、查看与导出考核成绩 |
| `trainee` | `737NG@2026` | `viewer` | 只读浏览、全局部件检索、参加实训考核并查看本人成绩 |

上线公网前请立即在「管理控制台 → 账户与权限」修改默认密码。

## Linux 云服务器一键部署（Docker Compose + HTTPS）

```bash
git clone https://github.com/tzwdj01/vr-cloud-platform.git
cd vr-cloud-platform
chmod +x deploy.sh && ./deploy.sh
```

随后参考 `Caddyfile.example` 将域名反向代理到 `127.0.0.1:8800` 自动签发 HTTPS 证书。
