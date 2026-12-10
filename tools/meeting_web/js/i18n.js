// 界面文字的多语言：默认中文，可切日语。只管界面文字；发言、结论、角色名、议题、服务端错误等内容原样显示。
// 语言选择和查看器（trace_view.html）共用 localStorage 键 ui_lang（zh / ja）；URL 参数 ?lang=ja|zh 优先，并写回 localStorage。
// Node 里（没有 window）直接 import 也能用：一律中文。

export const LANG_KEY = 'ui_lang';
export const LANGS = ['zh', 'ja'];
const HTML_LANG = { zh: 'zh-CN', ja: 'ja' };

export const DICT = {
  zh: {
    'app.title': '会议室',
    'app.me': '我：{me}',
    'app.writable': '可参与',
    'app.readonly': '只读',
    'app.pageError': '页面出错：{msg}',
    'nav.list': '会议列表',
    'nav.new': '开会',
    'lang.label': '语言',

    'common.loading': '加载中…',
    'common.requestFailed': '请求失败',
    'common.unreachable': '连不上服务',
    'common.unreachableEllipsis': '连不上服务…',
    'common.viewer': '查看器',

    'api.unreachable': '连不上服务：{msg}',
    'api.httpFail': '请求失败（HTTP {status}）',

    'status.outside': '流程在做会议以外的事',
    'status.running': '进行中',
    'status.waiting': '等待中',
    'status.done': '已结束',
    'status.error': '出错',
    'status.aborted': '已中止',
    'status.interrupted': '被打断',

    'verb.speech': '发言',
    'verb.reply': '回答追问',
    'verb.check': '判断',
    'verb.decision': '写结论',

    'turn.running': '{role} 正在{verb}…',
    'turn.runningAny': '会议进行中…',
    'turn.waitingMe': '轮到你（{role}）{verb}',
    'turn.waitingOther': '等 {role} {verb}…',
    'turn.done': '会议已结束',
    'turn.outside': '流程在做会议以外的事（会议还没开始，或开完了在等别的步骤）',
    'turn.error': '会议出错：{error}',
    'turn.unknownError': '未知错误',
    'turn.aborted': '会议已被中止',
    'turn.interrupted': '会议被打断了（服务重启过），要在查看器里点续跑',

    'list.noTopic': '（没有记录议题）',
    'list.topicFailed': '（读不了议题）',
    'list.waiting': '等待中…',
    'list.empty': '还没有会议',
    'list.emptyHint': '点上面的「开会」开一场',

    'start.back': '回会议列表',
    'start.readonly': '这是只读的服务，不能开会，只能看',
    'start.topicPh': '这场会要讨论什么',
    'start.backgroundPh': '背景（可不填）',
    'start.repoPh': '代码目录（可不填）：AI 只读看这里的代码，相对 workflow_demo 或绝对路径',
    'start.noCards': '没有可选的角色卡',
    'start.add': '加入',
    'start.human': '人',
    'start.humanOption': '{name}（人）',
    'start.noAttendees': '还没有选参会者',
    'start.up': '上移',
    'start.down': '下移',
    'start.remove': '移除',
    'start.errTopic': '请填写议题',
    'start.errAttendee': '请至少选一位参会者',
    'start.topic': '议题',
    'start.background': '背景',
    'start.repo': '代码目录',
    'start.attendees': '参会者（按发言顺序）',
    'start.pool': '可选的角色卡',
    'start.chosen': '已选参会者',
    'start.moderator': '主持人',
    'start.noEntry': '这个服务里没有会议入口（meeting.zs）',

    'room.pending.speech.running': '正在发言…',
    'room.pending.speech.waiting': '等待发言…',
    'room.pending.reply.running': '正在回答追问…',
    'room.pending.reply.waiting': '等待回答…',
    'room.pending.check.running': '正在判断…',
    'room.pending.check.waiting': '等待判断…',
    'room.pending.decision.running': '正在写结论…',
    'room.pending.decision.waiting': '等待写结论…',
    'room.pending.error': '这一步出错了',
    'room.replyTo': '回答追问',
    'room.replyToWhoQ': '回答 {who} 的追问：{q}',
    'room.replyToWho': '回答 {who} 的追问',
    'room.you': '（你）',
    'room.agree': '认可',
    'room.disagree': '不认可',
    'room.ask': '点名 {who}：{q}',
    'room.check': '主持判断',
    'room.checkYes': '可以出结论',
    'room.checkNo': '还要再议',
    'room.noDisagreement': '没有分歧了',
    'room.decision': '结论',
    'room.reasons': '理由',
    'room.dissent': '保留意见',
    'room.noDissent': '没有保留意见',
    'room.todo': '待办',
    'room.noTodo': '没有待办',
    'room.back': '← 会议列表',
    'room.newMsg': '有新消息 ↓',
    'room.attendees': '参会',
    'room.moderator': '主持',
    'room.background': '背景',
    'room.minutes': '会议记录',
    'room.noSpeech': '还没有人发言',
    'room.round': '第 {n} 轮',
    'room.refreshFailed': '刷新失败：{msg}',
    'room.notMeeting': '这不是一场会议',

    'form.sent': '已交上去，会议接着进行',
    'form.send': '发送',
    'form.replyPh': '回答他的追问…',
    'form.speechPh': '说点什么…',
    'form.noAsk': '不点名',
    'form.questionPh': '要问他的问题',
    'form.questionPhWho': '要问 {who} 的问题',
    'form.errSpeech': '请写发言内容',
    'form.errSpeechMax': '发言最多 {max} 字',
    'form.errAskNoQ': '点名了就要写问题',
    'form.errQNoAsk': '没点名问谁，问题不会被问：请选一位，或清空问题',
    'form.agree': '认可现在的方向',
    'form.askLabel': '点名',
    'form.yourReply': '你的回答',
    'form.yourSpeech': '你的发言',
    'form.hint': 'Enter 发送，Shift+Enter 换行',
    'form.disPh': '每行一条，没有就空着',
    'form.summaryPh': '一两句话',
    'form.checkSubmit': '提交判断',
    'form.errDone': '请选择能不能出结论',
    'form.errCheckSummary': '请写这一轮讨论到哪了',
    'form.canConclude': '能不能出结论？',
    'form.yes': '可以出结论',
    'form.no': '还要再议一轮',
    'form.disLabel': '还没解决的分歧，每行一条',
    'form.checkSummaryLabel': '这一轮讨论到哪了',
    'form.decisionSubmit': '提交结论',
    'form.who': '谁',
    'form.what': '做什么',
    'form.todoRemove': '删除',
    'form.todoAdd': '+ 加一条待办',
    'form.errDecision': '请写结论',
    'form.errReasons': '至少写一条理由',
    'form.errSummary': '请写一句话总结',
    'form.errTodo': '待办要同时写谁和做什么',
    'form.decisionLabel': '定下来的结论',
    'form.reasonsLabel': '理由，每行一条',
    'form.dissentLabel': '保留意见，每行一条（可不写）',
    'form.todoLabel': '待办（可不写）',
    'form.summaryLabel': '一句话总结',
    'form.task': '议题和要求',
    'form.material': '会议材料',

    'handoff.label.content': '需求（已按会议结论填好，可以改）',
    'handoff.label.goal': '目标（已按会议结论填好，可以改）',
    'handoff.label.project': '项目目录（work/ 下；用一个新名字，不要和已有项目重名）',
    'handoff.label.review_attendees': '评审会参会者（逗号分隔，按发言顺序；想自己参加就加上 HUMAN）',
    'handoff.label.moderator': '评审会主持人（不填是 MODERATOR；填 HUMAN 就是你来主持）',
    'handoff.hint': '把会议结论当成需求，交给一个流程去做。不需要就不用管。',
    'handoff.loading': '加载入口…',
    'handoff.title': '交给流程',
    'handoff.loadFailed': '取不到能启动的流程：{msg}',
    'handoff.none': '没有能接收会议结论的流程：入口脚本要用「# 参数：」声明 content 或 goal。',
    'handoff.start': '启动流程',
    'handoff.required': '（必填）',
    'handoff.errRequired': '请填写 {param}',
    'handoff.errMax': '{param} 最多 {max} 字',
    'handoff.started': '已启动：',
    'handoff.startedHint': '（在查看器里看进度）',
    'handoff.startedMsg': '流程已启动',
    'handoff.startFailed': '启动失败',
    'handoff.entry': '交给哪个流程',

    'model.wf.frontend_workflow': '前端流程',
    'model.wf.project_workflow': '整项目流程',
    'model.wf.project_meeting_workflow': '整项目流程（架构评审会）',
    'model.wf.refactor_workflow': '重构流程',
    'model.wf.change_workflow': '改项目流程',
    'model.embeddedTopic': '「{label}」里的会',
    'model.embeddedBackground': '（会议材料在每一步的参考文本里，轮到你时在表单上方可以展开看）',
    'model.noBackground': '无',
    'model.noModeratorYet': '（还没轮到主持人）',
  },
  ja: {
    'app.title': '会議室',
    'app.me': '自分：{me}',
    'app.writable': '参加可能',
    'app.readonly': '閲覧のみ',
    'app.pageError': 'ページでエラーが発生しました：{msg}',
    'nav.list': '会議一覧',
    'nav.new': '会議を始める',
    'lang.label': '言語',

    'common.loading': '読み込み中…',
    'common.requestFailed': 'リクエストに失敗しました',
    'common.unreachable': 'サービスに接続できません',
    'common.unreachableEllipsis': 'サービスに接続できません…',
    'common.viewer': 'ビューア',

    'api.unreachable': 'サービスに接続できません：{msg}',
    'api.httpFail': 'リクエストに失敗しました（HTTP {status}）',

    'status.outside': 'フローは会議以外を処理中',
    'status.running': '進行中',
    'status.waiting': '待機中',
    'status.done': '終了',
    'status.error': 'エラー',
    'status.aborted': '中止',
    'status.interrupted': '中断',

    'verb.speech': '発言',
    'verb.reply': '追加質問への回答',
    'verb.check': '判定',
    'verb.decision': '結論の作成',

    'turn.running': '{role} が{verb}中…',
    'turn.runningAny': '会議は進行中です…',
    'turn.waitingMe': 'あなた（{role}）の番です：{verb}',
    'turn.waitingOther': '{role} の{verb}を待っています…',
    'turn.done': '会議は終了しました',
    'turn.outside': 'フローは会議以外の処理中です（会議がまだ始まっていないか、終了後に別のステップを待っています）',
    'turn.error': '会議でエラーが発生しました：{error}',
    'turn.unknownError': '不明なエラー',
    'turn.aborted': '会議は中止されました',
    'turn.interrupted': '会議が中断されました（サービスが再起動しました）。ビューアで再開してください',

    'list.noTopic': '（議題の記録がありません）',
    'list.topicFailed': '（議題を読み込めません）',
    'list.waiting': '待機中…',
    'list.empty': 'まだ会議がありません',
    'list.emptyHint': '上の「会議を始める」から始めてください',

    'start.back': '会議一覧に戻る',
    'start.readonly': 'このサービスは閲覧専用のため、会議を始めることはできません',
    'start.topicPh': 'この会議で話し合う内容',
    'start.backgroundPh': '背景情報（任意）',
    'start.repoPh': 'コードディレクトリ（任意）：AI がここのコードを読み取り専用で参照します。workflow_demo からの相対パスか絶対パス',
    'start.noCards': '選べるロールカードがありません',
    'start.add': '追加',
    'start.human': '人間',
    'start.humanOption': '{name}（人間）',
    'start.noAttendees': 'まだ参加者が選ばれていません',
    'start.up': '上へ',
    'start.down': '下へ',
    'start.remove': '外す',
    'start.errTopic': '議題を入力してください',
    'start.errAttendee': '参加者を 1 人以上選んでください',
    'start.topic': '議題',
    'start.background': '背景情報',
    'start.repo': 'コードディレクトリ',
    'start.attendees': '参加者（発言順）',
    'start.pool': '選べるロールカード',
    'start.chosen': '選んだ参加者',
    'start.moderator': '司会',
    'start.noEntry': 'このサービスには会議の入口（meeting.zs）がありません',

    'room.pending.speech.running': '発言中…',
    'room.pending.speech.waiting': '発言待ち…',
    'room.pending.reply.running': '追加質問に回答中…',
    'room.pending.reply.waiting': '回答待ち…',
    'room.pending.check.running': '判定中…',
    'room.pending.check.waiting': '判定待ち…',
    'room.pending.decision.running': '結論を作成中…',
    'room.pending.decision.waiting': '結論待ち…',
    'room.pending.error': 'このステップでエラーが発生しました',
    'room.replyTo': '追加質問への回答',
    'room.replyToWhoQ': '{who} からの追加質問への回答：{q}',
    'room.replyToWho': '{who} からの追加質問への回答',
    'room.you': '（あなた）',
    'room.agree': '賛成',
    'room.disagree': '反対',
    'room.ask': '{who} に質問：{q}',
    'room.check': '司会の判定',
    'room.checkYes': '結論を出せる',
    'room.checkNo': 'さらに議論が必要',
    'room.noDisagreement': '意見の相違はもうありません',
    'room.decision': '結論',
    'room.reasons': '理由',
    'room.dissent': '反対意見',
    'room.noDissent': '反対意見はありません',
    'room.todo': 'ToDo',
    'room.noTodo': 'ToDo はありません',
    'room.back': '← 会議一覧',
    'room.newMsg': '新着メッセージ ↓',
    'room.attendees': '参加者',
    'room.moderator': '司会',
    'room.background': '背景情報',
    'room.minutes': '会議の記録',
    'room.noSpeech': 'まだ誰も発言していません',
    'room.round': 'ラウンド {n}',
    'room.refreshFailed': '更新に失敗しました：{msg}',
    'room.notMeeting': 'これは会議ではありません',

    'form.sent': '送信しました。会議はこのまま続きます',
    'form.send': '送信',
    'form.replyPh': '追加質問への回答を入力…',
    'form.speechPh': 'メッセージを入力…',
    'form.noAsk': '指名しない',
    'form.questionPh': '相手への質問',
    'form.questionPhWho': '{who} への質問',
    'form.errSpeech': '発言内容を入力してください',
    'form.errSpeechMax': '発言は {max} 文字以内にしてください',
    'form.errAskNoQ': '指名した場合は質問を入力してください',
    'form.errQNoAsk': '指名していないため、質問は送られません。相手を選ぶか、質問を消してください',
    'form.agree': '今の方向性に賛成',
    'form.askLabel': '指名',
    'form.yourReply': 'あなたの回答',
    'form.yourSpeech': 'あなたの発言',
    'form.hint': 'Enter で送信、Shift+Enter で改行',
    'form.disPh': '1 行に 1 項目。なければ空欄のままで',
    'form.summaryPh': '1〜2 文で',
    'form.checkSubmit': '判定を送信',
    'form.errDone': '結論を出せるかどうか選んでください',
    'form.errCheckSummary': 'このラウンドで議論がどこまで進んだか書いてください',
    'form.canConclude': '結論を出せますか？',
    'form.yes': '結論を出せる',
    'form.no': 'もう 1 ラウンド議論する',
    'form.disLabel': '未解決の意見の相違（1 行に 1 項目）',
    'form.checkSummaryLabel': 'このラウンドの議論の到達点',
    'form.decisionSubmit': '結論を送信',
    'form.who': '担当',
    'form.what': '内容',
    'form.todoRemove': '削除',
    'form.todoAdd': '+ ToDo を追加',
    'form.errDecision': '結論を入力してください',
    'form.errReasons': '理由を 1 つ以上書いてください',
    'form.errSummary': 'ひとことまとめを書いてください',
    'form.errTodo': 'ToDo には担当と内容の両方を書いてください',
    'form.decisionLabel': '決まった結論',
    'form.reasonsLabel': '理由（1 行に 1 項目）',
    'form.dissentLabel': '反対意見（1 行に 1 項目・任意）',
    'form.todoLabel': 'ToDo（任意）',
    'form.summaryLabel': 'ひとことまとめ',
    'form.task': '議題と依頼内容',
    'form.material': '会議資料',

    'handoff.label.content': '要件（会議の結論から入力済み・編集できます）',
    'handoff.label.goal': '目標（会議の結論から入力済み・編集できます）',
    'handoff.label.project': 'プロジェクトディレクトリ（work/ 配下。既存のプロジェクトと重ならない新しい名前にしてください）',
    'handoff.label.review_attendees': 'レビュー会議の参加者（カンマ区切り・発言順。自分も参加する場合は HUMAN を追加）',
    'handoff.label.moderator': 'レビュー会議の司会（空欄なら MODERATOR、HUMAN にすると自分が司会）',
    'handoff.hint': '会議の結論を要件としてフローに渡し、作業させます。不要であればそのままで構いません。',
    'handoff.loading': '入口を読み込み中…',
    'handoff.title': 'フローに渡す',
    'handoff.loadFailed': '起動できるフローを取得できません：{msg}',
    'handoff.none': '会議の結論を受け取れるフローがありません。入口スクリプトの「# 参数：」で content または goal を宣言してください。',
    'handoff.start': 'フローを起動',
    'handoff.required': '（必須）',
    'handoff.errRequired': '{param} を入力してください',
    'handoff.errMax': '{param} は {max} 文字以内にしてください',
    'handoff.started': '起動しました：',
    'handoff.startedHint': '（進捗はビューアで確認できます）',
    'handoff.startedMsg': 'フローを起動しました',
    'handoff.startFailed': '起動に失敗しました',
    'handoff.entry': '渡す先のフロー',

    'model.wf.frontend_workflow': 'フロントエンドフロー',
    'model.wf.project_workflow': 'プロジェクト全体フロー',
    'model.wf.project_meeting_workflow': 'プロジェクト全体フロー（アーキテクチャレビュー会議）',
    'model.wf.refactor_workflow': 'リファクタリングフロー',
    'model.wf.change_workflow': 'プロジェクト変更フロー',
    'model.embeddedTopic': '「{label}」内の会議',
    'model.embeddedBackground': '（会議資料は各ステップの参考テキストにあります。自分の番になったら、フォームの上で開いて見られます）',
    'model.noBackground': 'なし',
    'model.noModeratorYet': '（まだ司会の番ではありません）',
  },
};

let current = null;

function win() {
  return typeof window !== 'undefined' ? window : null;
}

function storage() {
  try {
    const w = win();
    return w && w.localStorage ? w.localStorage : null;
  } catch (e) {
    return null; // 隐私模式等取 localStorage 会抛
  }
}

function urlLang() {
  try {
    const w = win();
    if (!w || !w.location) return null;
    const v = new URLSearchParams(w.location.search || '').get('lang');
    return LANGS.includes(v) ? v : null;
  } catch (e) {
    return null;
  }
}

function applyHtmlLang(lang) {
  try {
    const w = win();
    const el = w && w.document && w.document.documentElement;
    if (el && typeof el.setAttribute === 'function') el.setAttribute('lang', HTML_LANG[lang]);
  } catch (e) { /* ignore */ }
}

// 读当前语言：URL 参数 > localStorage > 中文。URL 参数会写回 localStorage
export function initLang() {
  let lang = urlLang();
  const st = storage();
  if (lang) {
    try { if (st) st.setItem(LANG_KEY, lang); } catch (e) { /* ignore */ }
  } else {
    let saved = null;
    try { saved = st ? st.getItem(LANG_KEY) : null; } catch (e) { saved = null; }
    lang = LANGS.includes(saved) ? saved : 'zh';
  }
  current = lang;
  applyHtmlLang(lang);
  return lang;
}

export function getLang() {
  if (!win() || !win().document) return 'zh'; // Node 里直接 import：中文
  if (current === null) initLang();
  return current;
}

// 切换语言：存 localStorage、改 <html lang>；地址里带了 ?lang= 就一起改掉，免得刷新又变回去
export function setLang(lang) {
  if (!LANGS.includes(lang)) return getLang();
  current = lang;
  const st = storage();
  try { if (st) st.setItem(LANG_KEY, lang); } catch (e) { /* ignore */ }
  applyHtmlLang(lang);
  try {
    const w = win();
    if (w && w.location && w.history && typeof w.history.replaceState === 'function') {
      const u = new URL(w.location.href);
      if (u.searchParams.has('lang')) {
        u.searchParams.set('lang', lang);
        w.history.replaceState(w.history.state, '', u.href);
      }
    }
  } catch (e) { /* ignore */ }
  return lang;
}

export function t(key, params) {
  const d = DICT[getLang()] || DICT.zh;
  let s = d[key];
  if (s === undefined || s === '') s = DICT.zh[key];
  if (s === undefined) return key;
  if (!params) return s;
  return s.replace(/\{(\w+)\}/g, (m, k) => (params[k] === undefined || params[k] === null ? '' : String(params[k])));
}
