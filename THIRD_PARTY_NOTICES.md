# 第三方声明与开源致谢（Third-Party Notices & Acknowledgements）

本项目（PSL · 个人服务器启动器，原名「MC 开服台 / MCServerClient」）在开发过程中参考了以下开源项目、工具与公共服务的思路或协议规范。在此向所有作者与贡献者致谢。

## 1. PCL / Plain Craft Launcher（特别致敬）

> **通用弹窗与基础控件风格参考补充说明（2026-12-28）**：PSL 通用确认/提示弹窗、实例与环境表单弹窗、模组详情弹窗、规则导入与向导弹窗、基础按钮/复选框/下拉框样式以及 Windows 桌面壳原生对话框参考了 PCL 原版通用消息框 `MyMsgText` / `MyMsg` 与基础控件 `MyButton`、`MyCheckBox`、`MyTextBox`、`MyComboBox` 的公开界面几何与配色规范（7px 外框圆角、23px 标题与左缩进 7px、标题下 2px 通栏分割线、正文线下 13px、按钮 28px 高 / 3px 圆角 / 12px 间距 / 按钮组右端距分割线右端 8px / 从左到右 Btn1→Btn2→Btn3 主按钮在左、取消在右、颜色 `#343d4a`/`#0b5bcb`/`#ce2111`、hover `#1370f3`/`#ff4c4c` 与 `#e0eafd`、危险提示标题/线 `#ff4c4c` 而主按钮保持 Red 描边 `ColorType.Red` 非实心红、复选框 18px 蓝底白勾方框、纯平移上下位移无缩放的弹窗进退场曲线）。前端以独立样式层 `web/css/v7/12-pcl-controls.css` 与轻量行为层 `web/js/v7/27-pcl-controls.js` 用 HTML/CSS/原生 JavaScript 实现，桌面壳原生兜底弹窗以 C# GDI+ `desktop/PslMessageDialog.cs` 独立实现，均未复制或翻译其 VB/C# 业务与事件代码。在此向龙腾猫跃（Hex-Dragon）与 PCL 社区致谢。

> **账号登录窗口界面参考补充说明（2026-12-28）**：PSL 账号登录窗口参考了 PCL 原版 `Pages/PageLaunch/PageLaunchLeft.xaml`、`PageLoginMs.xaml(.vb)`、`PageLoginAuth.xaml(.vb)` 与 `Controls/MyRadioButton.xaml(.vb)`、`MyButton.xaml(.vb)`、`MyMsgLogin.xaml` 的公开界面布局结构（300px 内容宽、居中胶囊单选、下拉首项「添加新账号」与行内删除、224×28 输入列、账号为空「注册账号」/非空「找回密码」动态文案、设备码弹窗标题分割线与右下三按钮）、官方配色板与圆角规范（`#343d4a #0b5bcb #1370f3 #4890f5 #96c0f9 #d5e6fd #e0eafd #eaf2fe`、按钮/输入框圆角 3px、胶囊圆角 13.5px、外框圆角 7px），以及 `Modules/Base/ModBase.vb` `Logo` 中公开的矢量图标几何路径（`IconButtonShield`、`IconButtonUser`）。上述界面均以 HTML/CSS/原生 JavaScript 在 PSL 的 WebView2 前端独立实现，未复制或翻译其 VB/C# 事件与业务逻辑代码；同时出于安全考虑未照搬「记住密码」明文本地存储，改为真实兑现的「记住账号」（仅持久化用户名）。在此向龙腾猫跃（Hex-Dragon）与 PCL 社区致谢。

- **原作者**：龙腾猫跃（Hex-Dragon）及 PCL 社区（PCL Community）
- **参考仓库**：`https://github.com/Hex-Dragon/PCL2` 与社区维护分支 `https://github.com/PCL-Community/PCL2-CE`
- **致敬说明**：PSL 的许多桌面体验设计理念——简洁首屏、平移直上配合曲线的页面/折叠动效、加载期同构骨架屏、地址/口令输入识别、模组与运行库下载多源与镜像容错思路、CurseForge MurmurHash2 文件指纹与文件识别思路、CurseForge 多下载域名变体与无直链拼接规则（参考原版 `Modules/Resource/ResourceVersion.vb`、`Modules/Minecraft/ModDownload.vb` 及 CE `Comp/File.cs`、`Download/Network.cs` 公开规则）、官方加载器安装流程思路、Java 精确版本区间判定规则（参考原版 `Modules/Minecraft/ModJava.vb`）、三级崩溃诊断优先级规则与中文建议模板思路（参考原版 `Modules/Minecraft/ModCrash.vb`）——均受益于 PCL 多年积累的优秀实践。第三期（朋友端自动补齐客户端环境稳定性）进一步参考了以下公开协议/调度规则：自适应多连接分段下载与慢段/失败劈半参数思想（CE `Network/Downloader/AdaptiveRangeDownloader.cs` 与原版 `Modules/Network/ModNet.vb`）、MirrorZ `/bmclapi` 路径映射与 `nth` 分流公式及 OptiFine `preview_` 镜像路径与自定义仓库不兜底 Mojang 404 规则（CE `Network/DownloadSources.cs`、`Minecraft/Library/Net.cs` 与原版 `ModDownload.vb` 的 `DlSourceLibraryGet`）、原生库分类器缺失时按 Maven 坐标回退拼路径（CE `Minecraft/Library/Core.cs`）、资源索引根级 `virtual` / `map_to_resources` 落盘规则（CE `Minecraft/GameAssets/GameAssets.cs`）、原生库中文路径回退纯 ASCII 目录与旧 dll 清理（CE `Launch/Natives.cs`），以及库 `rules` 中 `os.name=unknown` 通配、`os.version` 正则、`os.arch` 64 位排除 `x86`/`arm` 规则（原版 `Modules/Minecraft/ModMinecraft.vb` 的 `McJsonRuleCheck`）。第四期（客户端启动参数兼容与安装器稳定性）进一步参考了以下公开规则与公开数据表：Java 参数引号切分与同 key 覆盖去重规则（原版 `Modules/Minecraft/ModLaunch.vb` 的 `SplitJavaArguments`、`DeduplicateJavaArguments`，CE `Launch/ArgumentsGame.cs`、`Launch/ArgumentsJvm.cs`）、OptiFine TweakClass 去重置末尾与 OptiFine classpath 置倒数第二（`ModLaunch.vb`、`ArgumentsGame.cs`）、按 `releaseTime > 2023-04-04` 区分 `--quickPlayMultiplayer` 与 `--server`/`--port`（CE `Launch/Arguments.cs`、`ModLaunch.vb`）、`${user_type}` 与 `${primary_jar}` 占位符取值（`ModLaunch.vb`）、`-Dlog4j2.formatMsgNoLookups` 与 `-Djava.net.preferIPv4Stack` JVM 安全兜底参数（`Arguments.cs`）、FreeType（Minecraft2Shell 安全漏洞）原生库公开补丁坐标/SHA-1/大小数据表（CE `Minecraft/Library/NativeOverrides.cs` 与资源 `lwjgl-native-overrides.json`）、`inheritsFrom` 继承链自引用忽略/循环检测与 `jar` 指定核心版本解析（CE `Minecraft/McInstance.cs`、`Minecraft/Library/Core.cs`）、JSON 数组合并语义（`PCL.Core/Utils/JsonCompat.cs`）、Forge/NeoForge 安装器镜像优先与预下载外部依赖/剔除安装器自产本体 jar/MOJMAPS 映射预下载思路（CE `Install/LoaderInstallerInstall.cs`）、OptiFine Reflector 崩溃日志特征（CE `Minecraft/CrashAnalysis/Detection/CrashRuleCatalog.cs`），并通过原版 `Modules/Minecraft/ModWatcher.vb` 核实 PCL 并无数字退出码专属诊断表（因此不编造退出码映射）。在此郑重致敬龙腾猫跃与 PCL 社区开发者。
- **许可证边界声明（重要）**：
  - 原版 `Hex-Dragon/PCL2` 及其部分模块采用作者自定义许可证（含衍生作品命名等限制条款），`PCL2-CE` 仓库中 `PCL.Launcher` / `PCL.Launcher.Core` 等子目录亦保留自定义许可证。
  - **本项目未复制、搬运上述自定义许可证范围内的 C#/VB.NET 源代码**。PSL 后端与前端均以 Python 标准库与原生 JavaScript 独立实现；上述 `ModLaunch.vb` / `ResourceVersion.vb` / `ModDownload.vb` / `ModJava.vb` / `ModCrash.vb` / `ModMinecraft.vb` / `ModNet.vb` / `ModWatcher.vb` 以及 CE `Comp/File.cs`、`Download/Network.cs`、`Network/Downloader/AdaptiveRangeDownloader.cs`、`Network/DownloadSources.cs`、`Minecraft/Library/Net.cs`、`Minecraft/Library/Core.cs`、`Minecraft/GameAssets/GameAssets.cs`、`Launch/Natives.cs`、`Launch/ArgumentsGame.cs`、`Launch/ArgumentsJvm.cs`、`Launch/Arguments.cs`、`Minecraft/Library/NativeOverrides.cs`、`Minecraft/McInstance.cs`、`Install/LoaderInstallerInstall.cs`、`Minecraft/CrashAnalysis/Detection/CrashRuleCatalog.cs` 与 `PCL.Core/Utils/JsonCompat.cs`（以及公开补丁坐标数据表 `lwjgl-native-overrides.json`）仅用于阅读理解公开规则、协议事实与公开数据表（如参数引号切分与平铺去重规则、OptiFine Tweak/classpath 顺序、`releaseTime` 与 QuickPlay/`--server` 分界日期、占位符定义、FreeType 补丁 Maven 坐标与官方 SHA-1/字节大小、继承链与 `jar` 解析规则、安装器依赖预下载与 MOJMAPS 路径推导、崩溃日志正则特征等），再用 Python 从零独立编写（含 PSL 自有的安全脱敏、本次报告时间窗过滤、结构化精简输出、Mojang `java-runtime` 幂等下载器、`.part` 精确偏移记账与单流 `"wb"` 回退防脏字节、仅内存修正参数而不改写用户磁盘版本 JSON、预拉取失败非阻断降级与自产 jar 排除防跳过补丁、全链路白名单校验与点边界域名后缀匹配等），未逐行翻译或粘贴原 VB/C# 函数实现。
  - **不搬运 PCL 私有二进制资源与服务器**：PSL 不下载、不打包、不伪造 PCL 内嵌的私有二进制 jar（如 `lwjgl-unsafe-agent.jar`、`legacyfix.jar`、`JavaWrapper.jar` 或 `forge-installer` wrapper），不连接或依赖 PCL 下载服务器；所有库、补丁 jar 与客户端/加载器文件仅从 Mojang 官方、加载器官方 Maven 或 BMCLAPI / MirrorZ / MCIM / Modrinth 等公开源获取并做哈希校验。OptiFine 参数修正仅在启动命令内存中完成，绝不回写修改用户磁盘上的版本 JSON。
  - 对于参考了 `PCL2-CE` 中 Apache License 2.0 许可范围文件设计思路的部分（如通用哈希合并/镜像列表选取与自适应分段调度思路等），在此一并按 Apache License 2.0 声明归属：**Copyright (c) PCL Community contributors**，许可证全文见本文末尾「附录：Apache License 2.0」。

## 2. frp（fatedier/frp）

- **用途**：内网穿透 sidecar 客户端（PSL 使用内置 `frpc` 配合樱花映射官方 API 完成内网隧道转发，无需用户另行安装樱花启动器）。
- **项目地址**：`https://github.com/fatedier/frp`
- **许可证**：Apache License 2.0（Copyright (c) fatedier and contributors）。
- 若发行包附带 `frpc` 二进制，其二进制版权归 fatedier 及 frp 贡献者所有，按 Apache License 2.0 分发。

## 3. Minecraft 相关官方安装与元数据（运行时按需下载，不随源码分发）

- **Minecraft / Mojang / Microsoft**：Minecraft 客户端、原版库、资源文件与 Mojang 官方 `java-runtime` Java 运行时（gamma/delta/epsilon/jre-legacy 等组件）的版权归 Mojang AB / Microsoft 所有。PSL 仅在用户本机运行时，从 Mojang 官方端点（`piston-meta.mojang.com`、`piston-data.mojang.com`、`launchermeta.mojang.com`、`launcher.mojang.com`、`resources.download.minecraft.net`、`libraries.minecraft.net`）或其公开镜像（如 BMCLAPI，`https://bmclapi2.bangbang93.com`）拉取用户安装所需的运行文件，**不在本仓库中打包或再分发任何 Minecraft 受版权保护的 jar/资源文件与 Java 运行时二进制**。启动游戏要求用户使用自己的微软正版账号（或用户自建的 Yggdrasil 外置登录服务）登录，不绕过正版校验。
- **NeoForge / Minecraft Forge / Fabric**：各加载器安装器与运行库版权归各自项目与贡献者所有。PSL 通过各加载器官方安装流程（`--install-client`）或官方元数据在朋友本机安装客户端运行环境。
- **Modrinth**：模组公开元数据与文件下载接口（`https://api.modrinth.com`），遵循 Modrinth 平台 API 条款。
- **MCIM 镜像（`https://mod.mcimirror.top` 等公开镜像）**：用于模组哈希/指纹检索与 CDN 文件镜像回退，感谢镜像站维护者。
- **BMCLAPI、MirrorZ 与高校镜像站**：PSL 客户端库/资源下载仅连接 Mojang 官方源、BMCLAPI（`bmclapi2.bangbang93.com`）及其 302 跳转的公开 CDN 分发域（`*.mcsw.io`、`*.mangofanfan.cn` 帆域 CDN、`*.sakura.sld.tw` 赞助商专用子域——按点边界后缀精确匹配，**绝不泛放行公共 DDNS 后缀 `sld.tw`**）、MirrorZ 统一入口（`mirrors.cernet.edu.cn/bmclapi/...?nth=N`）及其解析出的公开高校镜像节点（NYIST、LZU、NJU、HIT、USTC、SJTU 等精确白名单域名，含 SJTU 对象存储 `s3.jcloud.sjtu.edu.cn`）。下载器允许在上述**已逐一列入白名单的 https 域名**之间进行有限次 302/307 跳转（仅放行 `https`、点边界后缀匹配 `*.mcsw.io`/`*.mangofanfan.cn`/`*.sakura.sld.tw` 或精确高校域名，拒绝带账密的 URL），大文件分段下载在探测阶段解析一次 302 并把全部 Range 分段固定到该白名单内的真实 CDN 直链，文件落盘前强制核对 Mojang/名片给出的 SHA1/SHA512/大小。感谢 bangbang93 与 MirrorZ、各高校镜像站维护者。
- **CurseForge**：对于无法通过免 Key 公共指纹接口解析到公网下载地址的模组，PSL **不抓取绕过 CurseForge 限制**，而是由房主本机已有的模组文件经加密哈希（SHA-1）校验后通过房主自己的隧道直接传给受邀朋友（房主直传兜底）。

---

## 附录：Apache License 2.0

```
                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS
```
