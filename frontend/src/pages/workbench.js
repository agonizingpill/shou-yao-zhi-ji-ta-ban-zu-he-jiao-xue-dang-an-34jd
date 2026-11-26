import {request} from '../api.js';
import {el, display} from '../dom.js';
import {status, titleBlock} from '../widgets.js';

export const title = '课堂对拍工作台';
export const key = 'workbench';

const LABELS = {
  held: '待交对拍',
  submitted: '已对拍',
  expired: '已超时腾位',
};

function formBox(label, help, fields, onSubmit, refresh) {
  const notice = status('');
  const button = el('button', {type: 'submit'}, label);
  const form = el('form', {class: 'action'},
    el('h3', {}, label), el('p', {}, help),
    el('div', {class: 'fields'}, fields.map(field => el('label', {},
      el('span', {}, field.label),
      el('input', {name: field.name, required: '', type: field.type || 'text',
                    value: field.initial ?? ''})))),
    button, notice);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    button.disabled = true;
    notice.className = 'status';
    const data = Object.fromEntries(new FormData(form));
    try {
      await onSubmit(data, notice);
      notice.classList.add('ok');
      await refresh();
    } catch (error) {
      notice.textContent = error.message;
      notice.classList.add('error');
    } finally {
      button.disabled = false;
    }
  });
  return form;
}

function slotBadge(board) {
  return el('p', {class: 'slots'},
    `名额 ${board.used_slots}/${board.capacity} · 余位 ${board.remaining_slots}`,
    el('span', {class: 'ttl'}, `领样有效 ${board.ttl_seconds} 秒（十分钟未交自动腾位）`));
}

function claimableTable(rows, onClaim) {
  if (!rows.length) return status('暂无待领样段：名额已满或本节尚未入账判别。');
  return el('div', {class: 'scroll'}, el('table', {},
    el('thead', {}, el('tr', {},
      ['排序', '样段', '预测纹样', '把握', '操作']
        .map(text => el('th', {scope: 'col'}, text)))),
    el('tbody', {}, rows.map((row, index) => el('tr', {},
      el('td', {}, String(index + 1)),
      el('td', {}, row.segment),
      el('td', {}, row.suggestion),
      el('td', {}, display(row.confidence)),
      el('td', {}, el('button', {
        class: 'mini',
        onclick: () => { void onClaim(row.segment); },
      }, '领样'))))));
}

function claimsTable(rows) {
  if (!rows.length) return status('本节还没有领样记录。');
  return el('div', {class: 'scroll'}, el('table', {},
    el('thead', {}, el('tr', {},
      ['凭据', '样段', '技师', '状态', '领样时间', '到期时间', '交对拍时间']
        .map(text => el('th', {scope: 'col'}, text)))),
    el('tbody', {}, rows.map(row => el('tr', {},
      el('td', {}, row.id), el('td', {}, row.segment), el('td', {}, row.technician),
      el('td', {}, LABELS[row.status] || row.status),
      el('td', {}, row.claimed_at || '—'), el('td', {}, row.expires_at || '—'),
      el('td', {}, row.submitted_at || '—'))))));
}

export async function render(root, role) {
  let filterLesson = '上午练习';
  let filterLoom = 'LM-EAST';
  const writeRoles = ['operator', 'reviewer'];
  const canWrite = writeRoles.includes(role);

  const boardHost = el('section', {class: 'ledger', 'aria-label': '工作台看板'});
  const boardNotice = status('');

  const refresh = async () => {
    try {
      const params = new URLSearchParams();
      if (filterLesson) params.set('lesson', filterLesson);
      if (filterLoom) params.set('loom', filterLoom);
      const data = await request('/workbench' + (params.toString() ? '?' + params : ''));
      const boards = data.boards;
      if (!boards.length) {
        boardHost.replaceChildren(el('h2', {}, '课堂对拍工作台'),
          status('还没有判别记录。先在右侧提交本节判别计算并入账。'));
        return;
      }
      boardHost.replaceChildren(el('h2', {}, '课堂对拍工作台'),
        ...boards.map(board => {
          const onClaim = async segment => {
            boardNotice.className = 'status';
            try {
              const out = await request('/workbench/claim',
                {lesson: board.lesson, loom: board.loom, segment});
              boardNotice.textContent = `已领取 ${segment}，凭据 ${out.claim}，到期 ${out.expires_at}`;
              boardNotice.classList.add('ok');
              await refresh();
            } catch (error) {
              boardNotice.textContent = error.message;
              boardNotice.classList.add('error');
            }
          };
          return el('article', {class: 'board'},
            el('h3', {}, `${board.lesson} · ${board.loom}`),
            slotBadge(board),
            el('h4', {}, '按规矩排序的待领样段'),
            claimableTable(board.claimable, onClaim),
            el('h4', {}, '领样与对拍凭据'),
            claimsTable(board.claims));
        }));
    } catch (error) {
      boardHost.replaceChildren(el('h2', {}, '课堂对拍工作台'), status(error.message, 'error'));
    }
  };

  const predictForm = formBox('提交本节判别计算',
    '同架已对拍样段训练同一个模型，给本节全部待对拍样段判纹样，返回计算号。',
    [{name: 'loom', label: '织架号', initial: filterLoom},
     {name: 'lesson', label: '节次', initial: filterLesson}],
    async (data, notice) => {
      const job = await request('/workbench/predict', data);
      notice.textContent = '计算已排队，任务号 ' + job.token;
      filterLesson = data.lesson;
      filterLoom = data.loom;
    }, refresh);

  const recordForm = formBox('入账判别记录',
    '计算完成后凭任务号入账；迟到的结果会自动跳过期间已对拍的样段并重排待领。',
    [{name: 'loom', label: '织架号', initial: filterLoom},
     {name: 'lesson', label: '节次', initial: filterLesson},
     {name: 'token', label: '计算任务号'}],
    async (data, notice) => {
      const out = await request('/workbench/record-predictions', data);
      notice.textContent = `已入账 ${out.recorded.length} 条，跳过 ${out.skipped.length} 条；模型 ${out.model_key}`;
      filterLesson = data.lesson;
      filterLoom = data.loom;
    }, refresh);

  const claimForm = formBox('领样',
    '同一段只交给一人；仅可领取排序内且有余位的样段，凭据十分钟有效。',
    [{name: 'loom', label: '织架号', initial: filterLoom},
     {name: 'lesson', label: '节次', initial: filterLesson},
     {name: 'segment', label: '样段号'}],
    async (data, notice) => {
      const out = await request('/workbench/claim', data);
      notice.textContent = `领样凭据 ${out.claim}，到期 ${out.expires_at}`;
    }, refresh);

  const submitForm = formBox('交对拍',
    '只认本人仍有效的领样凭据；交后样段转为已对拍并继续占用本节名额。',
    [{name: 'claim', label: '领样凭据号'}],
    async (data, notice) => {
      const out = await request('/workbench/submit-check', data);
      notice.textContent = `样段 ${out.segment} 已交对拍（${out.id}）`;
    }, refresh);

  const filterForm = el('form', {class: 'action filter-bar'},
    el('h3', {}, '看板筛选'),
    el('div', {class: 'fields'},
      el('label', {}, el('span', {}, '节次'),
        el('input', {value: filterLesson, oninput: e => { filterLesson = e.target.value; }}),),
      el('label', {}, el('span', {}, '织架号'),
        el('input', {value: filterLoom, oninput: e => { filterLoom = e.target.value; }}))),
    el('button', {type: 'button', onclick: refresh}, '刷新看板'));

  const actions = canWrite
    ? el('section', {class: 'actions'}, filterForm, predictForm, recordForm, claimForm, submitForm)
    : el('section', {class: 'actions'}, filterForm);

  root.replaceChildren(
    titleBlock('课堂工作台', title,
      '每架每节四个对拍名额：同一模型判纹样，先补全未占名额的纹样再按把握从低到高领样；领样十分钟未交自动腾位，交对拍只认本人有效凭据。'),
    el('div', {class: 'work stack'},
      el('div', {}, boardHost, boardNotice), actions));
  await refresh();
}
