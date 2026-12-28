import { GUIDE_FOLDER_SVG as folderSvg, GUIDE_OPEN_SVG as openSvg, GUIDE_NAV_BOOK_SVG, GUIDE_HELP_BTN_SVG } from '../icons/icons.js';
import { $, S, apiPost, curInst, esc, toast } from './01-core-state.js';
import { navTo } from './05-chrome-nav.js';

  /* ---------------- 使用指南：给小白看的操作与排错指引，业务页保持干净 ---------------- */
  /* 顶栏「?」按当前业务页映射到对应章节；侧栏「使用指南」保留上次阅读章节 */
  const TOPIC_BY_VIEW = {
    overview: 'start', invite: 'connect', backups: 'files', mods: 'mods',
    players: 'players', config: 'rules', logs: 'logs', instances: 'packs', tools: 'tools',
  };
  let currentTopic = 'start';
  let storageSig = '';

  function paths() {
    return (S.st && S.st.paths) || {};
  }

  function dirRowsHtml() {
    const p = paths();
    const rows = [
      ['server', '服务端目录', '服务端程序、配置和启动要用的文件都放在这个文件夹里', p.server_dir],
      ['world', '世界存档', '你建的房子、地图进度都存在这里（默认在里面的 world 文件夹）', p.world_dir],
      ['backups', '备份目录', '手动备份、定时备份和恢复前的保护点压缩包都放在这里', p.backups_dir],
      ['mods', '服务端模组', '正在生效的服务端模组 .jar 文件；点「禁用」会把文件移到旁边的 mods_disabled 文件夹', p.mods_dir],
      ['client_mods', '客户端模组', '你本机客户端装模组的文件夹，用来对比服务端和客户端模组是否一样', p.client_mods_dir],
      ['packs_root', '整合包库', '存放整合包和 PCL 游戏版本的文件夹位置', p.packs_root],
      ['pack_staging', '上传暂存区', '拖入 ZIP / .mrpack 压缩包时临时放副本的地方；装完会自动删掉，残留的超过 24 小时也会自动清理', p.pack_staging_dir],
    ];
    return `<div class="v7-dir-list">${rows.filter((r) => r[3]).map(([key, label, desc, path]) => `
      <div class="v7-dir-row">
        <div class="v7-dir-main">
          <div class="v7-dir-title">${esc(label)}</div>
          <div class="v7-dir-path">${esc(path)}</div>
          <div class="v7-dir-desc">${esc(desc)}</div>
        </div>
        <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="open-dir" data-what="${esc(key)}">打开目录</button>
      </div>`).join('')}</div>`;
  }

  function chapters() {
    return [
      {
        id: 'start', num: '01', nav: '快速开服', title: '开服与启动',
        lead: '第一次开服只要三步；如果点了启动没反应、报错或卡住，直接看下面「开不起来怎么办」。',
        blocks: [
          { h: '第一次开服三步走', ol: [
            ['第 1 步：选好要开的服务器', '看左侧最上面的实例卡片：如果已经是你想开的服务器就不用动；不对就点这张卡片，在列表里换成别的实例，或者点「导入服务器包」新加一个。'],
            ['第 2 步：内存不懂就先用默认', '平时不用调内存。想改内存大小或定时备份时，点「启动服务器」旁边的齿轮图标进「实例设置」改；Java 路径在「工具箱 → 端口与运行环境」右上角「配置 Java 路径」里改。'],
            ['第 3 步：点「启动服务器」', '点「启动服务器」后等它跑进度。第一次启动如果出现协议提示，先点提示里的「同意 EULA 并写入」按钮，再点一次「启动服务器」就能起来。'],
          ] },
          { h: '开不起来怎么办（按这个顺序试）', ol: [
            ['先看报错说了什么', '点左侧「日志」，看顶部「状态与报错」页签：里面会直接用中文告诉你卡在哪、建议怎么修。启动失败时页面上出现的「看中文报错原因」按钮也是直接跳到这里的。'],
            ['如果是协议没同意', '回「启动」页，点提示里的「同意 EULA 并写入」，再点「启动服务器」（这是 Mojang 的规定，必须本人点一次同意）。'],
            ['如果是 Java 版本不对或找不到 Java', '点左侧「工具箱」，看「端口与运行环境」卡下方的 Java 信息：括号里当前主版本如果比「需要 ≥…」的数字小，就是 Java 太旧（比如 1.21 一般要 Java 21）。点这张卡右上角「配置 Java 路径」，在输入框里填入新版 Java 的 java.exe 完整路径再点「保存」。不知道怎么复制路径的看第 11 章「不会找 java.exe 路径怎么办」。'],
            ['如果是端口被占用', '报错里出现「端口被占用」或「Address already in use」时，去「工具箱 → 端口与运行环境」输入端口号点「检测端口」，看提示是不是「疑似残留 Java」（上次没关干净的旧服务端）。也可以去「服务器规则」把 server-port 从 25565 改成 25566 并点「保存配置」；如果开着穿透隧道，记得把隧道的本地端口也改成新端口。'],
          ] },
          { h: '想把服务器挂后台、朋友别掉线怎么关窗口', ul: [
            '服务器没在跑的时候点右上角 ×：软件直接正常退出。',
            '服务器正在跑、朋友在里面玩的时候点右上角 ×：会弹三个选项——点「最小化到托盘」：服务器继续在后台开，朋友不掉线，想找回窗口时双击屏幕右下角托盘区的小图标就行；点「停止并退出」：先保存世界、把服务器正常关掉再退出软件；点「取消」：什么都不动。',
            'Windows 关机或注销时如果服务器还在跑，电脑会先提示「正在保存服务器世界」把世界保存好，避免直接强制关机弄坏存档。',
          ] },
          { h: '接下来按你要做的事看这几章', links: [
            { label: '要登录游戏账号（正版 / 第三方）→', topic: 'account' },
            { label: '要让朋友从外面连进来 →', topic: 'connect' },
            { label: '要让朋友自动装好整合包进服 →', topic: 'share' },
          ] },
        ],
        actions: [{ label: '去启动页', primary: true, attrs: 'data-v7-act="nav" data-view="overview"' },
                  { label: '去看「状态与报错」', attrs: 'data-v7-act="open-logs-mode" data-mode="plain"' }],
      },
      {
        id: 'account', num: '02', nav: '账号登录', title: '游戏账号登录（正版与第三方）',
        lead: '开服务端不用登录游戏账号；需要登录的是用这台电脑启动 MC 客户端进服的时候（比如朋友一键补齐后拉起来玩）。',
        blocks: [
          { h: '我要不要登录游戏账号', ul: [
            '只在这台电脑上开服务器给朋友进：不用登录，直接选实例点「启动服务器」就行。',
            '要从 PSL 里直接启动 MC 客户端进服（特别是朋友用「一键补齐并进服」）：需要登录一个微软正版或第三方皮肤站账号，登录入口在侧栏最左下角那张账号卡。',
          ] },
          { h: '微软正版怎么登录', ol: [
            ['打开登录窗口', '点侧栏左下角的「登录游戏账号」（登录成功后这里会显示你的账号名），确认顶部选的是「正版」。'],
            ['开始登录', '上面下拉框选「添加新账号」，点右边的「登录」按钮。'],
            ['在网页上授权', '弹窗里会出现一串大号字母数字代码，点它复制，然后点「重新打开网页」。在打开的微软网页里粘贴这串代码，登录你自己的微软账号并点同意授权。'],
            ['授权完不用手动关窗', '网页提示成功后，这个登录框会自己关掉，左下角卡片也会变成你的游戏名。下次想换账号，打开窗口在下拉框里选中另一个账号再点「登录」就能切换；不想保留哪个账号，点它那一行右边的 × 并在确认框里确认即可。'],
          ] },
          { h: '第三方皮肤站（比如 LittleSkin）怎么登录', ul: [
            '填邮箱和密码：顶部切到「第三方」，默认就是 LittleSkin。填「邮箱」和「密码」两行，点「登录」就行。',
            '还没皮肤站账号或忘了密码：邮箱框空着时，右下角的蓝字链接是「注册账号」；把邮箱填进去以后，它会自动变成「找回密码」。点它会打开网页，按网页提示操作完再回来登录。',
            '用别的皮肤站：点最下面一行「认证服务器：LittleSkin」，在弹出的列表里选其他皮肤站，或者选「自定义认证服务器」——选自定义后上方会展开一行「地址」输入框，把对方给你的接口地址填进去即可。',
            '「记住账号」记的是什么：勾选后只把邮箱记下来方便下次少打几个字，密码不会被记住，每次重新打开登录框密码框都是空的。',
          ] },
          { h: '公用电脑用完怎么退出自己的账号', text: '登录信息会用 Windows 本机账户加密后，保存在你自己电脑的用户文件夹里（%LOCALAPPDATA%\\MCKaiFuTai\\accounts.json），只在你这台电脑上用来续登录和启动游戏，别人把这个文件拷走也解不开。在学校机房、网吧等公用电脑上用完，还是要打开左下角登录窗口，在下拉列表里点自己账号右边的 × 移除掉。如果校园网或公司网络拦截默认登录打不开微软页面，可以展开窗口最下面那行小字「自定义 Client ID」填自己的应用 ID 再试。' },
        ],
        actions: [{ label: '登录微软正版', primary: true, guideGo: 'login-ms' },
                  { label: '登录第三方皮肤站', guideGo: 'login-ygg' }],
      },
      {
        id: 'connect', num: '03', nav: '朋友联机', title: '朋友联机与樱花穿透',
        lead: '朋友在外地（不在你家 Wi-Fi）就开个樱花隧道把公网地址发给他；在同一个 Wi-Fi 下直接用局域网地址，不用开隧道。',
        blocks: [
          { h: '第一次给外地朋友开联机（四步走，双方都不用装樱花软件）', ol: [
            ['第 1 步：去樱花官网复制「访问密钥」', '点左侧「邀请联机」，在第一张卡「异地朋友连接」里点「去官网复制密钥 ↗」。打开网页后登录你的樱花账号（没有就免费注册一个；国内节点按国家规定需要先在樱花完成实名认证），在网页首页「账号信息」旁边点「查看访问密钥」，复制那串字符。注意：复制的是「访问密钥」，不是你的登录密码。忘了在哪找时，看卡片里的「密钥去哪复制？就 3 步」小提示就行。'],
            ['第 2 步：把密钥粘进来登录', '回到 PSL，把复制的密钥粘进穿透卡的输入框，点「登录」（或按回车）。登录成功后密钥会加密保存在你自己电脑上，并自动列出你樱花账号下的隧道，以后打开软件会自动登录。软件里已经内置了连接樱花的程序，不用再去下载樱花启动器。'],
            ['第 3 步：打开一条隧道开关', '登录后往下找到「隧道」区，优先选端口跟当前服务器对得上的隧道卡（推荐项排在前面），点那张卡片或它右边的开关把它打开。如果还没有隧道或想新开一条，点右上「新建隧道」，它会自动填好本地地址和当前游戏端口，选个推荐节点创建即可。如果弹提示说未实名或免费隧道数量满了，按提示去樱花官网处理后再点。'],
            ['第 4 步：复制公网地址发给朋友', '开关打开后稍等几秒，卡片上方会出现「公网连接地址」。点「复制公网地址」（或者「复制邀请口令」，里面带游戏版本和进服提示）发给朋友。朋友直接在 MC「多人游戏 → 添加服务器 / 直接连接」里粘贴这串地址就能进，朋友那边不需要装任何穿透软件。想断开时，再点一次那张隧道卡的开关或地址旁边的「关闭」。'],
          ] },
          { h: '想换密钥、手动填隧道号或不用樱花', text: '点穿透卡右上角的「其他线路」展开：里面可以换一个新的访问密钥、清除已保存的密钥、手动指定隧道 ID 来开关，也可以改用自己买服务器搭的 frp、OpenFrp 或其它配置。' },
          { h: '朋友是同一 Wi-Fi / 校园网（不用隧道）', ul: [
            '直接往下找「同一 Wi-Fi 直连」卡，把里面的地址（一般是 192.168 开头）发给同 Wi-Fi 的朋友复制进 MC 就行。',
            '注意：192.168 开头的地址出了你们这个路由器就没用了，千万别发给外地的网友。',
            '如果你和朋友都装了 Tailscale、ZeroTier 这类组网软件并进了同一个网络，这张卡下方会自动多出一个带网络名字的地址，复制那个地址发给同组网的朋友也能连（软件只找电脑里已经装好的组网，不会替你下载安装）。',
          ] },
          { h: '「好友」卡怎么用（看谁在线、一键加白）', ul: [
            '怎么互相加：点好友卡上的「复制我的口令」发给朋友（点旁边的铅笔图标可以改你的昵称和 MC 游戏 ID）。朋友打开他自己的 PSL，在好友卡点右上「加好友」，把你的口令粘进去点添加即可。直接粘 IP:端口 或一整段邀请话也能识别。',
            '为什么显示「未开服」：显示在线人数、延迟、版本，表示探到了对方开着的服务器；显示「未开服」表示对方此刻没开服（或者隧道没开），不代表他这个人不在线。打开邀请联机页会每 15 秒自动刷新一次，也可以点好友卡右上角的刷新小图标手动刷。',
            '每行能点的按钮：「复制地址」复制他的服务器地址；白名单开着时会有「加白」，点一下就把他加进白名单（没填游戏 ID 会在行内让你补填一次，下次自动记住）；垃圾桶图标是把他从你的好友列表删掉（只删你自己电脑里的记录，对方收不到通知，删前会弹确认框）。',
            '小限制：好友列表只存在你自己这台电脑上，换电脑要重新加；对方发你的口令只含昵称和地址，没有密码。',
          ] },
          { h: '朋友提示「你不在白名单中」怎么解决', ul: [
            '先问朋友要他游戏里的真实 ID（字母、数字、下划线，不是 QQ 昵称，也不是中文群名片）。',
            '加白名单的三个位置任选一处，效果完全一样（加了之后公网和局域网的朋友都能进）：在「同一 Wi-Fi 直连」卡底部的白名单输入框填 ID 点「加入白名单」；在好友那一行点「加白」；或者去左侧「玩家」页右上方填名字点「添加白名单」。服务器开着的时候加也是立刻生效，不用重启服务器。',
            '如果开的是离线模式（没开正版验证），进服前记得把白名单打开，不然谁都能进你的服。改正版验证（online-mode）去「服务器规则」页改，改完要重启服务器才生效。',
            '当你在没开白名单的离线模式下开公网隧道时，软件会弹窗提醒你开白名单防陌生人进服。可以直接点弹窗里的主按钮「开启白名单并继续」，它会先自动备份配置，再帮你把白名单打开。',
          ] },
          { h: '朋友就是进不来：点这里自动查原因', text: '让朋友告诉你他的游戏 ID，然后你在「邀请联机」页面拉到最下面，找到「朋友连不上？输入他的游戏 ID 帮你查原因」，点它右边的「展开排查」。把 ID 填进去（不记得不填也能查），点「开始检查」。软件会逐项告诉你有没有这些问题，能一键修的旁边会直接放修复按钮：服务端根本没启动；端口没监听或被别的程序占用；server-ip 错填成了 127.0.0.1；朋友的 ID 不在白名单里；以及你是不是把 192.168 开头的内网地址错发给了外地朋友。' },
          { h: '朋友提示「模组不匹配」怎么办', text: '先分清是你自己本机进不去，还是外地朋友进不去：如果朋友在进服时报「模组不匹配 / 缺少模组」，说明他电脑上的模组和你服务端装的不一样，最快的解决办法是让他用下一章的「发一个地址」自动补齐。而模组管理页里的「仅客户端」「有差异」筛选项，比的是你自己这台电脑上客户端 mods 文件夹和服务端 mods 文件夹，不是外地朋友的电脑。' },
          { h: '相关章节', links: [
            { label: '发一个地址，朋友自动补齐整合包进服 →', topic: 'share' },
            { label: '去「玩家」页批量管白名单 →', topic: 'players' },
          ] },
        ],
        actions: [{ label: '打开邀请联机页', primary: true, attrs: 'data-v7-act="nav" data-view="invite"' }],
      },
      {
        id: 'share', num: '04', nav: '一个地址进服', title: '发一个地址：朋友自动补齐并进服',
        lead: '房主只要配好一次服务端，之后发一个地址给朋友；朋友把地址粘进 PSL 按回车，软件会自动帮他下齐模组、装好 Java 并直接进服。',
        blocks: [
          { h: '房主怎么做（两步）', ol: [
            ['启动服务器并开启隧道', '先正常启动你的服务端，再到「邀请联机」开一条樱花隧道（第 03 章的方法）。穿透用的是跟你游戏同一个公网地址，不需要再去路由器或樱花后台多开端口，原版 MC 直接进也照常能用。'],
            ['点横条上的「复制地址」发出去', '隧道打开后，「异地朋友连接」卡下面会自动多出一条「发这一个地址给朋友就行」。点它右边的「复制地址」发给朋友就完事了。以后如果你在服务端加删了模组或改了配置，点这条横条最右边的刷新小图标更新一下，再叫朋友同步一次。'],
          ] },
          { h: '朋友怎么做（三步）', ol: [
            ['粘贴地址并回车', '朋友打开他自己的 PSL，点左侧「邀请联机」→ 找到「好友」卡 → 点右上「加好友」展开输入框 → 把房主发来的地址粘进去，直接按回车键。'],
            ['看看弹出来的预览卡缺什么', '粘贴后如果下方出现了「整合包分享」预览卡，说明识别到了房主分享的整合包。卡上会写清楚：整合包名字、MC 版本、总共多少个模组（多少能直接从网上下载、多少由房主电脑直接传给你）、要同步几个配置文件，以及你电脑现在缺什么（差几个模组、多大体积、要不要装游戏本体和加载器、缺不缺 Java）。如果按回车后只是加进了好友列表、没出现预览卡，说明对方给你的只是普通联机地址，直接点好友行上的「复制地址」去 MC 里进服就行。'],
            ['点「一键补齐并进服」', '点主按钮「一键补齐并进服」（已经全齐时按钮叫「启动并进服」）等着就行，好了会自动拉起游戏进服，不用你手动填地址。只想先把文件下好、晚点自己进，点「仅下载」；只想加个好友、不同步模组，点「仅加好友」。下载安装过程中想停，点进度条旁边的「取消」，已经下好的下次接着用不会重下。'],
          ] },
          { h: '朋友最担心的几件事，软件是怎么处理的', ul: [
            '会把我原来的 MC 游戏搞乱吗？不会。帮你装的客户端放在独立的新文件夹里（在 PSL 旁边的 PSLClient\\versions\\ 下），下载的 Java 放在 PSLClient\\runtime\\ 下。你电脑里原来的 .minecraft 文件夹、用 PCL 或官方启动器装的版本和存档，一概不动。',
            '我没装 Java 怎么办？不用你手动装。软件会自动看这套整合包需要哪个版本的 Java，先找你电脑里现成的，找不到就自动下载合适的 Java 放进 PSLClient 文件夹里用；游戏核心和 Forge / NeoForge / Fabric 加载器也会自动装好。',
            '模组下不到怎么办？网上能公开下的模组优先从国内镜像和 Modrinth 下载并核对完整性；网上下不到的、或者房主自己改的模组，直接从房主电脑传给你。只给服务端用的模组会自动跳过，不会塞进你的客户端让你崩。本地已经有同一个模组（哪怕改过文件名）也不会重复下载。',
            '我的画质和按键设置会被房主冲掉吗？只有第一次同步时会写入整套配置；之后再同步更新，你自己的画面、按键设置（存在 options.txt 里）不会被覆盖。更新换下来的旧模组会移进 mods_disabled 下的 psl-old-* 备份文件夹，不会直接删掉，想找回还能翻。房主电脑上的密码和后台管理配置也不会发给你。',
          ] },
          { h: '提示「未登录游戏账号」或进服闪退怎么办', ul: [
            '提示未登录：拉起游戏进服时需要有账号通过验证。预览卡上会直接出现「登录游戏账号」按钮，点它登录微软或第三方账号后再点「一键补齐并进服」；只是想先把文件下好，可以先点「仅下载」。登录方法看第 02 章。',
            '下载中途卡住或报错：先看当前正在下载的文件名，点「取消」后重新点一次「一键补齐并进服」会接着已下载的部分继续；也可以确认一下房主的隧道是不是一直开着。',
            '游戏拉起来后又退出来了：看第 10 章——结果卡下面会直接告诉你是内存不够、模组重复还是缺前置模组，照着改完点「再次启动」。',
          ] },
          { h: '相关章节', links: [
            { label: '去登录游戏账号（正版 / 第三方）→', topic: 'account' },
            { label: '游戏启动后崩溃怎么修 →', topic: 'logs' },
          ] },
        ],
        actions: [{ label: '去邀请联机页', primary: true, attrs: 'data-v7-act="nav" data-view="invite"' },
                  { label: '看樱花穿透详细步骤', guideGo: 'topic', arg: 'connect' }],
      },
      {
        id: 'files', num: '05', nav: '目录与备份', title: '文件目录与备份',
        lead: '存档、模组、备份压缩包都在哪？上面每张卡右边点「打开目录」就能直接打开文件夹，不用自己一层层找。',
        custom: 'dirs',
        blocks: [
          { h: '默认都放在哪里', ul: [
            '服务端：新初始化的服务端默认放在当前服旁边的同级文件夹里（弹窗里会预填完整路径，可以自己改），不会覆盖已有文件。',
            '世界存档和模组：都在服务端文件夹里面——世界默认在 world\\，正在用的模组在 mods\\，禁用的模组在旁边的 mods_disabled\\。',
            '备份：存在每个服务端自己的 backups\\ 文件夹里，互不串。你在「全部实例」里移除一个实例时，只是删掉软件里的登记记录，硬盘上的服务端文件夹、世界和备份都还在。',
            '拖包临时文件：你拖进来上传的压缩包会先存一份副本在软件目录的 data\\pack-staging\\ 里，装完就会自动删掉，异常没删掉的超过 24 小时也会自动清理。',
          ] },
          { h: '怎么备份世界、恢复备份会出事吗', ol: [
            ['手动或自动备份', '服务器开起来后，可以在运行面板点「立即备份」手动存一份；想自动定时备份，去「实例设置 → 运行策略」里填间隔分钟数（填 0 就是不自动备份）。也可以直接点本章最下面的「立即备份」按钮。'],
            ['服务器开着也能备份', '开着服备份时，软件会先让服务端把最新地图数据写进硬盘再打包，打包前后还会核对文件有没有变动。如果中途保存失败或文件变了，这次打包出来的压缩包会被丢弃并报错，不会留下损坏的压缩包。最稳的做法还是停服后备份。'],
            ['恢复备份不怕回不去', '恢复旧备份之前，软件会先把现在这个世界另外备份一份保护点（自动保留最近 3 份）。恢复过程中万一出错，会自动把原来的世界还原回来。'],
          ] },
        ],
        actions: [{ label: '去世界与备份', primary: true, attrs: 'data-v7-act="nav" data-view="backups"' },
                  { label: '立即备份', attrs: 'data-v7-act="backup-now"' }],
      },
      {
        id: 'packs', num: '06', nav: '导入整合包', title: '导入整合包与服务器包',
        lead: '别人发给你的 ZIP 服务端包、.mrpack 整合包，或者你电脑上已经有的服务端文件夹，都可以从这里弄进来。',
        blocks: [
          { h: '手里拿的是哪种包，对应怎么选', ul: [
            '电脑上已经有一个能开的服务端文件夹：直接登记它最省事。点下面的「导入服务器包」，在弹窗里选择或粘贴这个文件夹的路径识别，确认后就会加进实例列表——不会移动或改掉你原有的任何文件。',
            '作者给的完整服务端压缩包（ZIP，里面已经带启动参数文件）：软件会认出这是 NeoForge / Forge 服务端包，选一个全新的空文件夹让它解压装好就行。',
            '玩家在客户端用的 .mrpack 整合包：软件可以把里面的模组和配置转成服务端。转换前必须勾选弹窗里那行「我确认允许下载并运行官方 … 安装器（必需勾选）」，勾完「下载并初始化服务端」按钮才会亮。点了以后软件会自动下载官方安装器、下服务端需要的模组并核对完整性、把整合包里的配置覆盖进去（纯客户端用的模组和文件会自动跳过）。',
          ] },
          { h: '转 .mrpack 时有几个勾选项和限制要知道', ul: [
            '可选优化模组：窗口里 Lithium（服务端跑得更顺）、FerriteCore（省点内存）、Chunky（提前生成区块）这三个勾选项看需要勾，不勾也能正常开服。万一这几个辅助模组下载失败，只会在提示里说一句，不影响主服务端装好。',
            'CurseForge 的整合包（里面主要是 manifest.json）：因为官方接口限制，现在只能识别、不能自动转成服务端。遇到这种包，去整合包发布页看看作者有没有发「服务端包（Server Pack）ZIP」，或者找 Modrinth 的 .mrpack 版本。',
            'Fabric 加载器的 .mrpack：目前自动转服务端只支持 NeoForge 和 Forge，Fabric 的 .mrpack 暂时不能自动转。',
          ] },
          { h: '导入时保护电脑和原文件的几条规矩', ul: [
            '软件只解压和复制文件，绝不运行压缩包里带的 .bat / .sh / .ps1 脚本文件；网上下载的模组逐个核对文件完整性，不对的不装。',
            '只往新建的或空文件夹里装，绝不往你已经装了东西的非空文件夹里硬塞。中途任何一步失败，会把这次写进去的文件全部清掉、把刚才登记的实例记录撤掉，你原来的压缩包不动。',
            '同一时间只能跑一个导入任务，连点两次不会同时开两个。软件不代写 EULA（第一次启动仍需你本人点同意），也不会导入完擅自帮你开服。',
          ] },
        ],
        actions: [{ label: '导入服务器包', primary: true, attrs: 'data-v7-act="open-wizard"' },
                  { label: '全部实例', attrs: 'data-v7-act="nav" data-view="instances"' }],
      },
      {
        id: 'mods', num: '07', nav: '模组管理', title: '模组管理与下载',
        lead: '装好的模组在「模组列表」里管；想装新模组点旁边的「下载模组」页签直接搜。',
        blocks: [
          { h: '怎么找某个模组、怎么看两边差在哪', ul: [
            '「模组列表」页签：每一行左边是模组图标和名字（常见的会显示中文名），右边是版本和状态。模组太多时在上方搜索框打名字或英文名就能过滤。',
            '上面四个筛选按钮怎么用：「全部」看所有模组；「已禁用」看之前关掉没删的模组；「仅客户端」看你本机客户端装了、但服务端没装的模组；「有差异」看两端文件不一样的地方。想检查“我自己用 PCL 装的模组能不能进这台服务端”，看「仅客户端」和「有差异」这两个就行。',
          ] },
          { h: '每行最右边那排小图标各是干嘛的（鼠标放上去会显示名字）', ul: [
            '第 1 个「查看模组详情」：点开看模组编号、版本、文件大小和介绍。想关掉详情窗，点右上角 ×、按键盘 Esc、或者点弹窗外面的空白区域都可以。',
            '第 2 个「打开所在文件夹并定位这个 jar」：直接打开资源管理器并帮你选中这个模组文件，方便你自己拷给别人。',
            '第 3 个「禁用模组 / 启用模组」（按当前状态显示其中一个）：「禁用」不是删除！它只是把模组文件挪到旁边的 mods_disabled 文件夹里让服务端不加载，以后在「已禁用」筛选里点「启用模组」就能挪回来。服务器开着的时候点它会提示你先停服；先点「停止服务器」，再按弹出的确认框确认，改完下次启动服务器生效。',
            '最后 1 个「移入 Windows 回收站」（垃圾桶图标）：把这个模组放进回收站，后悔了去 Windows 回收站能还原。同样必须先停止服务器，并会在确认框里跟你核对一次。',
          ] },
          { h: '想装新模组去哪搜', text: '点模组页顶部的「下载模组」页签（或者点下面按钮直接过去），或者去「工具箱」的模组搜索卡也行。输入模组名字，软件会自动按你当前实例的 MC 版本和加载器（NeoForge/Forge）列出能用的模组，并标出支持的版本范围和下载量。选好版本点下载，去「工具箱 → 下载任务」里能看到下载进度。下载时留意模组适不适合服务端：像纯画面、光影、渲染类的模组一般只装客户端，装进服务端可能导致开不起来。' },
        ],
        actions: [{ label: '打开模组管理', primary: true, attrs: 'data-v7-act="nav" data-view="mods"' },
                  { label: '去「下载模组」搜模组', guideGo: 'mod-download' }],
      },
      {
        id: 'players', num: '08', nav: '玩家与白名单', title: '玩家、白名单与离线皮肤',
        lead: '在这里把朋友的游戏 ID 加进白名单、管理谁能进服；不开正版验证时怎么防冒名，也在这一章看。',
        blocks: [
          { h: '怎么加白名单、怎么给 OP（管理员）', ul: [
            '加人进白名单：点左侧「玩家」，在右上角的输入框里填朋友的游戏 ID，点「添加白名单」。下面列表里已经进过服的人，点他那一行的「加白名单」或「移出白名单」也能改，旁边标签会写明他在不在白名单里。',
            '想批量加 OP 或搬名单：去左侧「服务器规则」页，点右上角的「从其它实例导入规则」。在里面选另一个你以前开过的实例，勾上要导入的「规则」「whitelist.json（白名单）」或「ops.json（OP 管理员列表）」，先看一遍列出来的变动再点确认。端口号不会被带过来，原来的文件会自动存一份 *.bak-时间戳 备份；服务器开着的时候会拦住不让导，先停服再导。',
          ] },
          { h: '不开正版验证（离线模式）怕别人顶号怎么办', text: '把 online-mode 关掉（离线模式）以后，任何人只要在登录器里输入跟你们一样的名字，就能顶着那个名字进服，拿他的东西、用他的 OP 权限。所以开离线服一定要同时打开白名单。如果是朋友想进服但没皮肤或想保正版皮肤，可以在「服务器规则」页顶部的「离线联机与皮肤」卡里选一个方案：TrueUUID（推荐，正版玩家保留自己的皮肤和身份，离线玩家也能进）或 SkinsRestorer（用来换离线皮肤），只想简单联机不需要皮肤就选「不安装皮肤模组」。' },
          { h: '选了 TrueUUID 之后朋友怎么弄', text: 'TrueUUID 需要朋友和你在客户端都放同一个模组文件才能正常进。点安装后，软件会在这个服务端目录下自动生成一个名为「朋友客户端请放入-mods」的文件夹和使用说明——把这个文件夹整个打包发给朋友，让他按说明把里面的模组放进自己的客户端 mods 文件夹就行。配置改动前软件会先自动备份 server.properties.bak-时间戳（这是备份文件，改坏了能还原），下载模组时也会检查是不是对应你这个服务端加载器的版本。' },
        ],
        actions: [{ label: '打开玩家页', primary: true, attrs: 'data-v7-act="nav" data-view="players"' },
                  { label: '去配离线联机与皮肤', attrs: 'data-v7-act="nav" data-view="config"' }],
      },
      {
        id: 'rules', num: '09', nav: '服务器规则', title: '服务器规则怎么填',
        lead: '这里改难度、人数、白名单、端口这些游戏规则，只改配置不动你的地图存档。',
        blocks: [
          { h: '常用几项是干嘛的', ul: [
            '难度和模式：motd 是朋友在游戏多人列表里看到的这行简介文字；difficulty 是难度（peaceful 和平 / easy 简单 / normal 普通 / hard 困难）；gamemode 是默认模式（survival 生存 / creative 创造 / adventure 冒险）；hardcore 是极限模式（死了不能重生，慎开）；pvp 关掉后玩家之间打不掉血。',
            '人数和卡顿：max-players 是最多几个人同时在线；view-distance 和 simulation-distance 是视距和加载活动的范围——人多觉得卡的时候，先把这两项从 10 降到 8 试试。',
            '端口：server-port 是服务端监听的端口，默认 25565。改端口要在停服时改并保存重启，外网穿透隧道指向的本地端口也要跟着改。',
            '联机和权限：online-mode 是正版验证开关（关掉就是离线可进，记得配白名单）；white-list 是白名单总开关；enforce-whitelist 打开后，重载白名单时会把不在名单里的在线玩家也踢出去。spawn-protection 是出生点保护范围（0 表示不保护）。',
          ] },
          { h: '改完一定要记得点「保存配置」', text: '只要动过上面任何一项，窗口底部就会滑出来一条提示「有未保存的配置更改」，点右边的「保存配置」才会真正写进文件；直接切走是不生效的。每次保存前软件都会自动生成一个 server.properties.bak-时间戳 备份文件。像端口、正版验证、难度这几项改完需要重启服务器才完全生效。右上角「从其它实例导入规则」可以从别的服搬规则和白名单，「打开配置文件目录」则能直接打开文件夹手动改文件。' },
        ],
        actions: [{ label: '去服务器规则页改', primary: true, attrs: 'data-v7-act="nav" data-view="config"' }],
      },
      {
        id: 'logs', num: '10', nav: '日志与崩溃', title: '日志、报错与崩溃诊断',
        lead: '开的服务端报错看「日志」页；朋友用 PSL 一键进服闪退了，直接在原来的结果卡上看原因。',
        blocks: [
          { h: '服务端开不起来或运行中报错怎么查', ol: [
            ['先看「状态与报错」页签', '点左侧「日志」，默认就在「状态与报错」。这里会把常见故障翻译成中文结论和修复建议——比如 Java 版本太旧、分配内存不够、端口被别的程序占了、没同意 EULA、地图文件被占用、缺某个前置模组、或者把渲染用的客户端模组错装进了服务端。下面附上了对应的报错原文，方便核对。'],
            ['看不懂就复制给懂行的人看', '点工具栏的「复制诊断摘要」，把复制出来的内容直接发给懂开服的朋友，里面已经把隐私信息处理过了。'],
            ['需要看完整记录或手动发指令', '切到旁边的「完整日志」页签，就是服务器原版输出的全部日志：上面可以输关键词筛选，底部输入框可以直接给服务器发指令（比如输入 whitelist reload 回车重载白名单）。'],
          ] },
          { h: '朋友用 PSL「一键进服」后游戏闪退怎么修', ol: [
            ['看结果卡上弹出来的诊断结论', '游戏拉起来又异常退出时，不用去翻文件夹找崩溃日志——回到 PSL 的邀请联机页面，原来的结果卡下面会直接展开一段中文诊断，告诉你最可能是什么原因、建议怎么处理。'],
            ['对照最常见的三种情况处理', '提示内存不够（英文常写 OOM 或 OutOfMemory）：给游戏多分点内存，或者关掉后台占内存的软件再试；点名了两个 jar 文件重复：说明同一个模组装了两份（比如文件名不同但模组一样），删掉其中一个多余的；提示缺前置依赖（如 fabric-api、cloth-config）：按列出来的模组编号把缺的那个装上再启动。'],
            ['改完点「再次启动」', '按提示处理完以后，直接点结果卡上的「再次启动」按钮重新拉起游戏。每次分析只看这一次新产生的日志，不会拿几天前的旧崩溃来误导你。'],
          ] },
          { h: '这些日志和诊断能直接发给别人求助吗', text: '可以。显示出来的日志片段和诊断会把登录用的令牌隐藏成 ***，也会把你的电脑用户目录路径藏起来，所以截图或者直接复制发给别人帮你排查，不会泄露你的账号登录信息。' },
        ],
        actions: [{ label: '状态与报错', primary: true, attrs: 'data-v7-act="open-logs-mode" data-mode="plain"' },
                  { label: '完整日志', attrs: 'data-v7-act="open-logs-mode" data-mode="raw"' },
                  { label: '打开工具箱', attrs: 'data-v7-act="open-tools"' }],
      },
      {
        id: 'tools', num: '11', nav: '工具箱', title: '工具箱使用说明',
        lead: '点侧栏下方的「工具箱」，里面四张卡分别管：清内存、查端口和 Java、搜模组下载、看下载进度。',
        blocks: [
          { h: '内存清理（电脑内存快满了用）', ul: [
            '手动清：点右上角的「立即清理」，软件会把其他软件暂时没用到的闲置内存腾出来，不会关掉你正在运行的程序（系统重要进程和正在开服的 Java 都会自动跳过）。清完下面会显示可用内存从多少变成多少、腾出了多少 MB；如果系统本身腾不出多少，也会直接写明原因。',
            '每次开服自动清：「每次开服前自动清理内存」默认是勾上的，点启动服务器前会先自动腾一次内存；清理没腾出来也不耽误开服。',
          ] },
          { h: '端口与运行环境（端口被占、Java 报错时来这里）', ul: [
            '查端口谁在用：输入端口号（默认填的是当前服务端端口）点「检测端口」。结果显示「空闲」说明没人占可以直接开；显示「已被占用」是别的程序在用；显示「疑似残留 Java」多半是上次的服务端没退干净，可以先把那个 Java 进程结束掉再开。',
            '看 Java 对不对：卡片下方会写出当前 Java 版本和路径，括号里会对比版本要求——比如显示「Java 21（主版本 21 / 需要 ≥21）」就是符合要求的；数字不够就是 Java 太旧。',
            '改 Java 路径：点这张卡右上角的「配置 Java 路径」，在弹窗的输入框里填入 java.exe 的完整路径（例如 D:\\Java21\\jdk-21\\bin\\java.exe）再点「保存」。注意弹窗里只有输入框、没有“浏览文件”按钮，路径要自己复制粘贴进来（复制方法看下面「不会找 java.exe 路径怎么办」）。Java 路径全软件通用，如果换玩不同 MC 版本时提示 Java 版本不对，来这里换成对应版本的 Java 路径。',
          ] },
          { h: '不会找 java.exe 路径怎么办（两种简单办法）', ul: [
            '办法一（复制文件路径，最省事）：打开资源管理器，进到你装的 Java 文件夹里的 bin 文件夹，找到名字叫 java 的应用程序（扩展名是 java.exe）。Windows 11 右键它选「显示更多选项」→「复制为路径」（Windows 10 按住 Shift 再右键它选「复制为路径」），回到 PSL 的 Java 路径输入框按 Ctrl+V 粘贴。注意：粘进去如果首尾多了一对英文双引号（"），把引号删掉，再点「保存」。',
            '办法二（复制文件夹地址再补文件名）：在资源管理器里双击进入 bin 文件夹，鼠标右键点窗口最上面的地址栏，选「复制地址」；回到输入框按 Ctrl+V 粘贴，然后在最后面手动加上 \\java.exe，点「保存」。',
          ] },
          { h: '模组搜索与下载（Modrinth）与下载任务', ul: [
            '怎么搜：在搜索框里打英文名或中文名（比如 Lithium 或 锂），确认旁边填的 Minecraft 版本和加载器跟你服务器一致，点「搜索模组」。不想打字直接点下面的 Lithium、FerriteCore、Chunky 三个快捷标签，会自动帮你填好搜。',
            '怎么下和看进度：搜出来后选一个适合你版本的文件下载到指定实例，它只会写进目标服务端的 mods 文件夹。下面「下载任务」卡里能看到每个下载进行到哪了、有没有下完或报错。',
          ] },
        ],
        actions: [{ label: '打开工具箱', primary: true, guideGo: 'open-tools' },
                  { label: '去模组管理', attrs: 'data-v7-act="nav" data-view="mods"' }],
      },
    ];
  }

  export function renderGuidePage() {
    const host = $('#view-guide');
    if (!host) return;
    const list = chapters();
    if (!list.some((c) => c.id === currentTopic)) currentTopic = 'start';
    const ch = list.find((c) => c.id === currentTopic);
    const bodyHtml = ch.blocks.map((b) => {
      let inner = `<h3>${esc(b.h)}</h3>`;
      if (b.ol) inner += `<ol class="v7-guide-ol">${b.ol.map(([t, d]) => `<li><b>${esc(t)}</b><span>${esc(d)}</span></li>`).join('')}</ol>`;
      if (b.ul) inner += `<ul class="v7-guide-ul">${b.ul.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>`;
      if (b.text) inner += `<p class="v7-guide-text">${esc(b.text)}</p>`;
      if (Array.isArray(b.links) && b.links.length) {
        inner += `<div class="v7-guide-links">${b.links.map((l) => `<button type="button" class="v7-rlink" data-guide-go="topic" data-guide-arg="${esc(l.topic)}">${esc(l.label)}</button>`).join('')}</div>`;
      }
      return `<section class="v7-guide-block">${inner}</section>`;
    }).join('');

    host.innerHTML = `<div class="v7-guide-wrap">
      <aside class="v7-guide-nav" aria-label="指南目录">
        <div class="v7-guide-nav-title">使用指南</div>
        ${list.map((c) => `<button type="button" class="v7-guide-toc ${c.id === currentTopic ? 'is-active' : ''}" data-v7-act="guide-topic" data-topic="${esc(c.id)}" title="${esc(c.title)}">
          <span class="v7-guide-num">${esc(c.num)}</span><span>${esc(c.nav || c.title)}</span>
        </button>`).join('')}
      </aside>
      <article class="v7-guide-main">
        <div class="v7-guide-crumb">${esc(ch.num)} / 使用指南</div>
        <h2 class="v7-guide-h2">${esc(ch.title)}</h2>
        <p class="v7-guide-lead">${esc(ch.lead)}</p>
        ${ch.custom === 'dirs' ? `<section class="v7-guide-block"><h3>当前实例的目录位置</h3>${dirRowsHtml()}</section>` : ''}
        ${bodyHtml}
        <div class="v7-guide-acts">
          ${ch.actions.map((a) => `<button type="button" class="gf-btn ${a.primary ? 'gf-btn--primary' : 'gf-btn--secondary'}" ${a.guideGo ? `data-guide-go="${esc(a.guideGo)}"${a.arg ? ` data-guide-arg="${esc(a.arg)}"` : ''}` : a.attrs}>${esc(a.label)}</button>`).join('')}
        </div>
      </article>
    </div>`;
  }

  /* 指南内部专属动作（不占用全局 data-v7-act，避免双重触发；仅在 #view-guide 上委托一次） */
  function handleGuideAction(btn) {
    const go = btn.getAttribute('data-guide-go');
    const arg = btn.getAttribute('data-guide-arg') || '';
    if (go === 'topic') {
      if (arg) openGuideTopic(arg);
      return;
    }
    if (go === 'login-ms' || go === 'login-ygg') {
      import('./24-account-login.js').then((m) => m.openAccountDialog(go === 'login-ms' ? 'ms' : 'ygg'))
        .catch(() => toast('打开登录窗口失败，请点左下角「登录游戏账号」', 'warn'));
      return;
    }
    if (go === 'open-tools') {
      import('./14-tools.js').then((m) => m.openTools()).catch(() => navTo('tools'));
      return;
    }
    if (go === 'mod-download') {
      navTo('mods');
      let tries = 0;
      const clickDownloadTab = () => {
        const tab = document.querySelector('#view-mods [data-mgr-mode="download"]') || document.querySelector('[data-mgr-mode="download"]');
        if (tab) { tab.click(); return; }
        if (++tries < 20) setTimeout(clickDownloadTab, 80);
      };
      clickDownloadTab();
    }
  }

  function bindGuideActionsOnce(host) {
    if (!host || host.dataset.guideActsBound === '1') return;
    host.dataset.guideActsBound = '1';
    host.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-guide-go]');
      if (!btn || !host.contains(btn) || btn.disabled) return;
      e.preventDefault();
      handleGuideAction(btn);
    });
  }

  function resetGuideScrollTop() {
    const sec = $('#view-guide');
    if (sec) sec.scrollTop = 0;
    const vp = $('.gf-viewport');
    if (vp) vp.scrollTop = 0;
    window.scrollTo(0, 0);
  }

  export function openGuide(topic, fromHelpButton) {
    if (topic) currentTopic = topic;
    else if (fromHelpButton) {
      if (S.view !== 'guide') currentTopic = TOPIC_BY_VIEW[S.view] || 'start';
    }
    // 侧栏「使用指南」无显式 topic 且非顶栏「?」时，保留 currentTopic（上次阅读位置）
    navTo('guide');
    renderGuidePage();
    resetGuideScrollTop();
  }

  export function openGuideTopic(topic) {
    currentTopic = topic || 'start';
    renderGuidePage();
    resetGuideScrollTop();
  }

  /* 在「世界与备份」页顶部放一张清爽的文件位置卡（随实例切换更新） */
  export function syncBackupsStorageCard() {
    const host = $('#view-backups');
    if (!host) return;
    let card = $('#v7-storage-card');
    if (!card) {
      card = document.createElement('div');
      card.id = 'v7-storage-card';
      card.className = 'v7-storage-card';
      const anchor = host.querySelector('.gf-stack') || host;
      anchor.insertBefore(card, anchor.firstChild);
    }
    const p = paths();
    const sig = JSON.stringify([p.server_dir, p.world_dir, p.backups_dir, p.mods_dir, p.pack_staging_dir]);
    if (sig === storageSig && card.dataset.done === '1') return;
    storageSig = sig;
    card.dataset.done = '1';
    card.innerHTML = `
      <div class="v7-storage-head"><h3>文件都在哪</h3><button type="button" class="v7-rlink" data-v7-act="open-guide" data-topic="files">完整目录说明 →</button></div>
      <div class="v7-storage-grid">
        ${[['world', '世界存档', p.world_dir], ['backups', '备份位置', p.backups_dir], ['server', '服务端目录', p.server_dir]].map(([k, label, path]) => `
          <div class="v7-storage-item">
            <div class="v7-storage-item-top">
              <div class="v7-storage-label"><span class="v7-storage-ico">${folderSvg}</span><span class="v7-storage-title">${esc(label)}</span></div>
              <button type="button" class="v7-storage-open" data-v7-act="open-dir" data-what="${esc(k)}" title="在资源管理器中打开" ${!path ? 'disabled' : ''}>打开${openSvg}</button>
            </div>
            <code class="v7-storage-path" title="${esc(path || '')}">${esc(path || '读取中…')}</code>
          </div>`).join('')}
      </div>`;
  }

  export function ensureGuideUI() {
    // 1) 侧栏「使用指南」入口
    const globalNav = $('#v7-nav-global-wrap');
    if (globalNav && !$('#v7-nav-guide')) {
      const wrap = document.createElement('div');
      wrap.innerHTML = `<button type="button" class="gf-nav-item" id="v7-nav-guide" data-v7-act="open-guide" title="查看使用说明、文件位置与联机指南">
        ${GUIDE_NAV_BOOK_SVG}
        <span class="gf-nav-text">使用指南</span>
      </button>`;
      const node = wrap.firstChild;
      const resBox = globalNav.querySelector('.v7-res');
      if (resBox) globalNav.insertBefore(node, resBox); else globalNav.appendChild(node);
    }

    // 2) 顶栏「?」按钮：跳到当前页对应的指南章节
    const actions = $('.gf-topbar-actions');
    if (actions && !$('#v7-help-btn')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'v7-help-btn';
      btn.className = 'gf-btn gf-btn--ghost gf-btn--icon';
      btn.setAttribute('data-v7-act', 'open-guide');
      btn.title = '使用指南：查看当前页面的用法说明';
      btn.setAttribute('aria-label', '打开使用指南');
      btn.innerHTML = GUIDE_HELP_BTN_SVG;
      const refresh = $('#btn-refresh-all', actions);
      actions.insertBefore(btn, refresh || actions.firstChild);
    }

    // 3) 独立视图容器（不挂进旧 GearForge.switchView 的视图键表）
    const vp = $('.gf-viewport');
    if (vp && !$('#view-guide')) {
      const sec = document.createElement('section');
      sec.id = 'view-guide';
      sec.className = 'gf-view gf-p-guide';
      sec.setAttribute('aria-label', '使用指南');
      vp.appendChild(sec);
      bindGuideActionsOnce(sec);
    } else if ($('#view-guide')) {
      bindGuideActionsOnce($('#view-guide'));
    }
  }
