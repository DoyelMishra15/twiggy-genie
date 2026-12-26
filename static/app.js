const $ = (s) => document.querySelector(s);
const authScreen = $('#authScreen');
const workspace = $('#workspace');
const authForm = $('#authForm');
const authError = $('#authError');
const messages = $('#messages');
const toolTrace = $('#toolTrace');
const chatForm = $('#chatForm');
const messageInput = $('#messageInput');
const money = (n) => `₹${Number(n || 0).toLocaleString('en-IN', {maximumFractionDigits: 2})}`;
let token = sessionStorage.getItem('twiggy_token') || '';
let currentUser = null;
let chatSessionId = sessionStorage.getItem('twiggy_session') || crypto.randomUUID();
sessionStorage.setItem('twiggy_session', chatSessionId);
let authMode = 'signup';
let voiceOutputEnabled = false;
let orderStreamAbort = null;
let activeTrackingOrderId = null;
let lastTrackingStatus = null;
const trackingStages = ['PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED'];

function setAuthMode(mode) {
  authMode = mode;
  document.querySelectorAll('.switch').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  $('#profileFields').classList.toggle('hidden', mode === 'login');
  $('#nameField').classList.toggle('hidden', mode === 'login');
  $('#authSubmitText').textContent = mode === 'signup' ? 'Create my account' : 'Log in';
  authError.textContent = '';
}
document.querySelectorAll('.switch').forEach(b => b.addEventListener('click', () => setAuthMode(b.dataset.mode)));

async function api(path, options = {}) {
  const headers = {'Content-Type': 'application/json', ...(options.headers || {})};
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, {...options, headers});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.message || `Request failed (${response.status})`);
  return data;
}

authForm.addEventListener('submit', async (event) => {
  event.preventDefault(); authError.textContent = '';
  const form = new FormData(authForm);
  const payload = {email: form.get('email'), password: form.get('password')};
  let path = '/api/auth/login';
  if (authMode === 'signup') {
    path = '/api/auth/signup';
    payload.profile = {
      name: form.get('name') || '', city: form.get('city'), diet: form.get('diet'),
      allergens: (form.get('allergens') || '').split(',').map(s => s.trim()).filter(Boolean),
      budget: Number(form.get('budget') || 500)
    };
  }
  try {
    const result = await fetch(path, {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)}).then(async r => {const d=await r.json(); if(!r.ok) throw new Error(d.detail || 'Unable to authenticate'); return d;});
    token = result.token; sessionStorage.setItem('twiggy_token', token); currentUser = result.profile;
    chatSessionId = crypto.randomUUID(); sessionStorage.setItem('twiggy_session', chatSessionId);
    await showWorkspace();
  } catch (e) { authError.textContent = e.message; }
});

$('#logoutBtn').addEventListener('click', () => { token=''; currentUser=null; sessionStorage.removeItem('twiggy_token'); chatSessionId=crypto.randomUUID(); sessionStorage.setItem('twiggy_session', chatSessionId); workspace.classList.add('hidden'); authScreen.classList.remove('hidden'); $('#logoutBtn').classList.add('hidden'); });

async function showWorkspace() {
  try { currentUser = await api('/api/profile'); }
  catch { token=''; sessionStorage.removeItem('twiggy_token'); return; }
  authScreen.classList.add('hidden'); workspace.classList.remove('hidden'); $('#logoutBtn').classList.remove('hidden');
  updateProfileHeader(); fillProfileEditor();
  await refreshCart();
}
function updateProfileHeader() {
  const name = currentUser.name || currentUser.email || 'Food lover';
  $('#profileName').textContent = name;
  $('#avatar').textContent = name.trim()[0]?.toUpperCase() || 'G';
  $('#profileSummary').textContent = `${currentUser.diet} · ${currentUser.city}`;
  $('#welcomeLine').textContent = `Your ${currentUser.diet} preferences are active in ${currentUser.city}.`;
}
function fillProfileEditor() {
  const f = $('#profileForm');
  f.city.value = currentUser.city || 'Bengaluru'; f.diet.value = currentUser.diet || 'veg';
  f.allergens.value = (currentUser.allergens || []).join(', '); f.budget.value = currentUser.budget || 500;
  f.address.value = currentUser.address || '';
}
$('#editProfileBtn').addEventListener('click', () => $('#profileEditor').classList.toggle('hidden'));
$('#cancelProfile').addEventListener('click', () => $('#profileEditor').classList.add('hidden'));
$('#profileForm').addEventListener('submit', async e => {
  e.preventDefault(); const f = new FormData(e.currentTarget);
  try {
    currentUser = await api('/api/profile', {method:'PATCH', body: JSON.stringify({city:f.get('city'), diet:f.get('diet'), allergens:f.get('allergens').split(',').map(s=>s.trim()).filter(Boolean), budget:Number(f.get('budget')), address:f.get('address')})});
    updateProfileHeader(); $('#profileEditor').classList.add('hidden'); await refreshCart();
    addMessage('assistant', currentUser.cart_cleared
      ? 'Your preferences have been updated. I cleared the old cart because your city, diet or allergen settings changed. Let’s build a fresh, safe order.'
      : 'Your preferences have been updated. I’ll use them for every new search and cart check.');
  } catch(err) { alert(err.message); }
});

function addMessage(role, text, typing = false) {
  const el = document.createElement('div'); el.className = `message ${role}`;
  const avatar = document.createElement('div'); avatar.className='message-avatar'; avatar.textContent = role === 'assistant' ? '✳' : '●';
  const body = document.createElement('div'); body.className='message-body';
  const meta = document.createElement('div'); meta.className='message-meta'; meta.textContent = role === 'assistant' ? 'GENIE · JUST NOW' : 'YOU · JUST NOW';
  const bubble = document.createElement('div'); bubble.className='bubble';
  if (typing) { bubble.innerHTML = 'Genie is thinking <span class="typing-dots"><i></i><i></i><i></i></span>'; }
  else bubble.innerHTML = formatText(text);
  body.append(meta,bubble); el.append(avatar,body); messages.append(el); messages.scrollTop=messages.scrollHeight;
  return bubble;
}
function formatText(text) {
  const escaped = String(text).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
  return escaped.replace(/\*\*(.*?)\*\*/g,'<strong>$1</strong>').replace(/\n/g,'<br>');
}
function showTrace(call) {
  const placeholder = toolTrace.querySelector('.trace-placeholder'); if(placeholder) placeholder.remove();
  const el=document.createElement('div'); el.className='trace-item';
  const args = JSON.stringify(call.arguments || {});
  const ok = !['blocked','error'].includes(call.status);
  const statusLabel = ok ? '✓' : '！';
  el.innerHTML = `<div class="trace-head"><span class="trace-check ${ok ? '' : 'trace-failed'}">${statusLabel}</span><span>${String(call.tool).toUpperCase()}</span><span class="trace-status">${escapeHtml(call.status || 'ok')}</span></div><div class="trace-args">${args.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}</div>`;
  toolTrace.prepend(el);
  while(toolTrace.children.length>10) toolTrace.lastChild.remove();
}
function renderCart(cart) {
  if(!cart) return;
  $('#cartCount').textContent = cart.item_count || 0;
  if(!cart.items || !cart.items.length) {
    $('#cartEmpty').classList.remove('hidden'); $('#cartItems').classList.add('hidden'); $('#cartTotals').classList.add('hidden'); $('#cartNotice').classList.add('hidden'); return;
  }
  $('#cartEmpty').classList.add('hidden'); $('#cartItems').classList.remove('hidden'); $('#cartTotals').classList.remove('hidden'); $('#cartNotice').classList.remove('hidden');
  $('#cartItems').innerHTML = cart.items.map(item => `<div class="cart-item"><div><strong>${escapeHtml(item.dish_name)}</strong><span>${item.quantity} × ${money(item.unit_price)} · ${item.eta_minutes} min ETA</span></div><b>${money(item.line_total)}</b></div>`).join('');
  $('#subtotal').textContent=money(cart.subtotal); $('#deliveryFee').textContent=money(cart.delivery_fee); $('#total').textContent=money(cart.total);
}
function escapeHtml(x){return String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function refreshCart(){try{renderCart(await api('/api/cart'));}catch(e){console.warn(e.message);}}

function speakText(text) {
  if (!voiceOutputEnabled || !('speechSynthesis' in window)) return;
  window.speechSynthesis.cancel();
  const plain = String(text).replace(/\*\*/g, '').replace(/\n/g, '. ').replace(/[•✦]/g, '');
  const utterance = new SpeechSynthesisUtterance(plain);
  utterance.lang = 'en-IN'; utterance.rate = 0.96; utterance.pitch = 1;
  window.speechSynthesis.speak(utterance);
}

function renderTracking(order) {
  const panel = $('#orderTracker');
  panel.classList.remove('hidden');
  $('#trackingOrderId').textContent = `Order ${order.id}`;
  $('#trackingStatus').textContent = String(order.status).replaceAll('_',' ');
  $('#trackingEta').textContent = order.status === 'DELIVERED' ? 'Delivered. Enjoy your meal!' : order.status === 'CANCELLED' ? 'This order has been cancelled.' : 'Status updates will appear here automatically.';
  const current = trackingStages.indexOf(order.status);
  $('#trackingSteps').innerHTML = trackingStages.map((stage, index) => `<div class="tracking-step ${index < current ? 'done' : ''} ${index === current ? 'current' : ''}">${stage.replaceAll('_',' ')}</div>`).join('');
  $('#cancelOrderBtn').disabled = ['DELIVERED','CANCELLED'].includes(order.status);
  $('#cancelOrderBtn').dataset.orderId = order.id;
  $('#trackingLive').textContent = ['DELIVERED','CANCELLED'].includes(order.status) ? 'COMPLETE' : 'LIVE';
}

async function startOrderStream(orderId) {
  if (!orderId || activeTrackingOrderId === orderId) return;
  if (orderStreamAbort) orderStreamAbort.abort();
  orderStreamAbort = new AbortController();
  activeTrackingOrderId = orderId; lastTrackingStatus = null;
  $('#orderTracker').classList.remove('hidden');
  $('#trackingOrderId').textContent = `Order ${orderId}`;
  $('#trackingStatus').textContent = 'CONNECTING';
  try {
    const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}/stream`, {
      headers: {Authorization: `Bearer ${token}`}, signal: orderStreamAbort.signal
    });
    if (!response.ok) throw new Error(`Tracking unavailable (${response.status})`);
    const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = '';
    while (true) {
      const {value,done} = await reader.read(); if (done) break;
      buffer += decoder.decode(value, {stream:true});
      const blocks = buffer.split('\n\n'); buffer = blocks.pop();
      for (const block of blocks) {
        const line = block.split('\n').find(x => x.startsWith('data: ')); if (!line) continue;
        const event = JSON.parse(line.slice(6));
        if (event.type === 'status') {
          const order = event.order; renderTracking(order);
          if (lastTrackingStatus && lastTrackingStatus !== order.status) {
            const update = `Order ${order.id} is now ${order.status.replaceAll('_',' ').toLowerCase()}.`;
            addMessage('assistant', update); speakText(update);
          }
          lastTrackingStatus = order.status;
        }
        if (event.type === 'error') {
          $('#trackingEta').textContent = event.message; return;
        }
        if (event.type === 'done') return;
      }
    }
  } catch (error) {
    if (error.name !== 'AbortError') $('#trackingEta').textContent = error.message;
  }
}

$('#cancelOrderBtn').addEventListener('click', async () => {
  const orderId = $('#cancelOrderBtn').dataset.orderId;
  if (!orderId || !confirm('Cancel this order?')) return;
  try {
    const order = await api(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {method:'POST'});
    renderTracking(order); addMessage('assistant', `Order ${order.id} has been cancelled.`);
  } catch (error) { addMessage('assistant', `I couldn't cancel the order: ${error.message}`); }
});

// Voice features are opt-in and use the browser's speech APIs. Nothing is recorded
// or uploaded by this UI until the user chooses to send the recognized text.
const voiceInputButton = $('#voiceInput');
const voiceToggleButton = $('#voiceToggle');
const SpeechRecognitionAPI = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SpeechRecognitionAPI) {
  voiceInputButton.addEventListener('click', () => {
    const recognition = new SpeechRecognitionAPI();
    recognition.lang = 'en-IN'; recognition.interimResults = true; recognition.continuous = false;
    let transcript = '';
    recognition.onresult = event => {
      transcript = Array.from(event.results).map(item => item[0].transcript).join(' ');
      messageInput.value = transcript; messageInput.style.height = 'auto';
      messageInput.style.height = Math.min(messageInput.scrollHeight,100)+'px';
    };
    recognition.onerror = event => addMessage('assistant', `Voice input stopped: ${event.error}. You can type your request instead.`);
    recognition.onend = () => voiceInputButton.classList.remove('listening');
    voiceInputButton.classList.add('listening');
    try { recognition.start(); } catch { voiceInputButton.classList.remove('listening'); }
  });
} else {
  voiceInputButton.disabled = true; voiceInputButton.title = 'Voice input is not supported by this browser.';
}
voiceToggleButton.addEventListener('click', () => {
  voiceOutputEnabled = !voiceOutputEnabled;
  voiceToggleButton.classList.toggle('active', voiceOutputEnabled);
  voiceToggleButton.setAttribute('aria-pressed', String(voiceOutputEnabled));
  if (!voiceOutputEnabled && 'speechSynthesis' in window) window.speechSynthesis.cancel();
});

async function sendMessage(text) {
  if(!text.trim()) return;
  addMessage('user',text); messageInput.value=''; messageInput.style.height='auto';
  const bubble=addMessage('assistant','',true);
  let assembled='';
  try {
    const response = await fetch('/api/chat/stream',{method:'POST',headers:{'Content-Type':'application/json',Authorization:`Bearer ${token}`},body:JSON.stringify({message:text,session_id:chatSessionId})});
    if(!response.ok) { const d=await response.json().catch(()=>({})); throw new Error(d.detail || 'Genie could not respond.'); }
    const reader=response.body.getReader(); const decoder=new TextDecoder(); let buffer=''; let finalResult=null;
    while(true){
      const {value,done}=await reader.read(); if(done) break;
      buffer+=decoder.decode(value,{stream:true});
      const blocks=buffer.split('\n\n'); buffer=blocks.pop();
      for(const block of blocks){
        const line=block.split('\n').find(s=>s.startsWith('data: ')); if(!line) continue;
        const event=JSON.parse(line.slice(6));
        if(event.type==='token'){assembled+=event.text; bubble.innerHTML=formatText(assembled); messages.scrollTop=messages.scrollHeight;}
        if(event.type==='tool_call') showTrace(event.call);
        if(event.type==='done') finalResult=event.result;
      }
    }
    if(finalResult){
      chatSessionId=finalResult.session_id; sessionStorage.setItem('twiggy_session',chatSessionId); renderCart(finalResult.cart);
      const orderId = finalResult.order?.id || finalResult.order?.order_id;
      if(orderId) startOrderStream(orderId);
    }
    if(!assembled) bubble.textContent='Genie did not return a message. Please try again.';
    else speakText(assembled);
  } catch(error){bubble.textContent=error.message;}
  await refreshCart();
}
chatForm.addEventListener('submit',e=>{e.preventDefault();sendMessage(messageInput.value);});
messageInput.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();chatForm.requestSubmit();}});
messageInput.addEventListener('input',()=>{messageInput.style.height='auto';messageInput.style.height=Math.min(messageInput.scrollHeight,100)+'px';});
document.querySelectorAll('.prompt-chip').forEach(b=>b.addEventListener('click',()=>sendMessage(b.dataset.prompt)));

if(token) showWorkspace();
