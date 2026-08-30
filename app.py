"""
Agay Ay Pickleball Courts - Single-file booking app
===================================================
Run:  python app_single.py
Deploy: just this one file + requirements (flask, flask-sqlalchemy)

Default admin password: agayay2026
"""

from flask import Flask, request, jsonify, redirect, url_for, session, flash, make_response, render_template_string
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta, time, date
from decimal import Decimal
from functools import wraps
import re, os, csv, io

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'agayay-pickleball-dev-secret-change-me')
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///agayay.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# ═══════════════════════════════════════════════════════════════
# MODELS
# ═══════════════════════════════════════════════════════════════
class Settings(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    rate_under_2h = db.Column(db.Numeric(10, 2), default=Decimal('250.00'))
    rate_2h_plus = db.Column(db.Numeric(10, 2), default=Decimal('200.00'))
    open_time = db.Column(db.String(5), default='06:00')
    close_time = db.Column(db.String(5), default='22:00')
    min_hours = db.Column(db.Float, default=0.5)
    site_name = db.Column(db.String(100), default='Agay Ay Pickleball Courts')
    contact_email = db.Column(db.String(120), default='')
    contact_phone = db.Column(db.String(30), default='')
    payment_note = db.Column(db.Text, default='Pay on site via Cash / GCash / Maya. Reference your booking number.')

class Court(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False, unique=True)
    is_active = db.Column(db.Boolean, default=True)
    is_maintenance = db.Column(db.Boolean, default=False)
    description = db.Column(db.String(200), nullable=True)

class TimeBlock(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    court_id = db.Column(db.Integer, db.ForeignKey('court.id'), nullable=True)
    start_dt = db.Column(db.DateTime, nullable=False)
    end_dt = db.Column(db.DateTime, nullable=False)
    reason = db.Column(db.String(200), default='Maintenance')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    court = db.relationship('Court', backref='blocks')

class Booking(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    court_id = db.Column(db.Integer, db.ForeignKey('court.id'), nullable=False)
    start_dt = db.Column(db.DateTime, nullable=False)
    end_dt = db.Column(db.DateTime, nullable=False)
    contact = db.Column(db.String(120), nullable=False)
    contact_type = db.Column(db.String(10), nullable=False)
    customer_name = db.Column(db.String(100), nullable=True)
    hours = db.Column(db.Float, nullable=False)
    rate_per_hour = db.Column(db.Numeric(10, 2), nullable=False)
    total_price = db.Column(db.Numeric(10, 2), nullable=False)
    status = db.Column(db.String(20), default='confirmed')
    payment_status = db.Column(db.String(20), default='unpaid')
    payment_method = db.Column(db.String(30), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    notes = db.Column(db.Text, nullable=True)
    confirmation_sent = db.Column(db.Boolean, default=False)
    court = db.relationship('Court', backref='bookings')

    def to_dict(self):
        return {
            'id': self.id, 'court_id': self.court_id,
            'court_name': self.court.name if self.court else '—',
            'start_dt': self.start_dt.isoformat(), 'end_dt': self.end_dt.isoformat(),
            'contact': self.contact, 'contact_type': self.contact_type,
            'customer_name': self.customer_name, 'hours': self.hours,
            'rate_per_hour': float(self.rate_per_hour), 'total_price': float(self.total_price),
            'status': self.status, 'payment_status': self.payment_status,
            'payment_method': self.payment_method, 'created_at': self.created_at.isoformat(),
            'notes': self.notes
        }

# ═══════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════
def get_settings():
    s = Settings.query.first()
    if not s:
        s = Settings()
        db.session.add(s)
        db.session.commit()
    return s

def calculate_price(start_dt, end_dt, settings=None):
    if settings is None:
        settings = get_settings()
    if end_dt <= start_dt:
        raise ValueError("End time must be after start time")
    hours = round((end_dt - start_dt).total_seconds() / 3600, 2)
    min_h = float(settings.min_hours or 0.5)
    if hours < min_h:
        raise ValueError(f"Minimum booking is {min_h} hours")
    rate = settings.rate_2h_plus if hours >= 2 else settings.rate_under_2h
    total = (rate * Decimal(str(hours))).quantize(Decimal('0.01'))
    return hours, rate, total

def is_valid_email(v):
    return bool(re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', v))

def is_valid_ph_phone(v):
    cleaned = re.sub(r'[\s\-\(\)]', '', v)
    return bool(re.match(r'^(\+63|0)?9\d{9}$', cleaned))

def normalize_phone(v):
    cleaned = re.sub(r'[\s\-\(\)]', '', v)
    if cleaned.startswith('0'): return '+63' + cleaned[1:]
    if cleaned.startswith('9') and len(cleaned) == 10: return '+63' + cleaned
    return cleaned

def parse_time_str(tstr):
    h, m = map(int, tstr.split(':'))
    return time(h, m)

def is_within_opening_hours(start_dt, end_dt, settings=None):
    if settings is None: settings = get_settings()
    open_t = parse_time_str(settings.open_time)
    close_t = parse_time_str(settings.close_time)
    if start_dt.date() != end_dt.date(): return False
    return start_dt.time() >= open_t and end_dt.time() <= close_t

def check_overlap(court_id, start_dt, end_dt, exclude_id=None):
    q = Booking.query.filter(
        Booking.court_id == court_id,
        Booking.status.in_(['confirmed', 'pending_payment']),
        Booking.start_dt < end_dt, Booking.end_dt > start_dt)
    if exclude_id: q = q.filter(Booking.id != exclude_id)
    return q.first() is not None

def check_blocked(court_id, start_dt, end_dt):
    return TimeBlock.query.filter(
        TimeBlock.start_dt < end_dt, TimeBlock.end_dt > start_dt,
        db.or_(TimeBlock.court_id == court_id, TimeBlock.court_id.is_(None))
    ).first()

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('is_admin'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated

def send_confirmation(booking):
    print(f"""
===== BOOKING CONFIRMATION =====
Ref: #{booking.id} | Court: {booking.court.name}
When: {booking.start_dt.strftime('%a %b %d, %Y %H:%M')} – {booking.end_dt.strftime('%H:%M')}
Duration: {booking.hours} hrs | Total: ₱{booking.total_price}
Contact: {booking.contact} | Name: {booking.customer_name or '—'}
Payment: {booking.payment_status} ({booking.payment_method or 'on site'})
================================
""")
    booking.confirmation_sent = True
    db.session.commit()

# ═══════════════════════════════════════════════════════════════
# BASE HTML (shared layout)
# ═══════════════════════════════════════════════════════════════
BASE = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{% block title %}{{ settings.site_name if settings else 'Agay Ay Pickleball' }}{% endblock %}</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script>tailwind.config={theme:{extend:{colors:{brand:{50:'#f0fdf4',100:'#dcfce7',200:'#bbf7d0',500:'#22c55e',600:'#16a34a',700:'#15803d',800:'#166534',900:'#14532d'}}}}}</script>
  <style>
    body{font-family:system-ui,-apple-system,sans-serif}
    .slot-booked{background:linear-gradient(135deg,#86efac,#4ade80)}
    .slot-blocked{background:repeating-linear-gradient(45deg,#fecaca,#fecaca 6px,#fca5a5 6px,#fca5a5 12px)}
    .slot-maintenance{background:repeating-linear-gradient(45deg,#e5e7eb,#e5e7eb 6px,#d1d5db 6px,#d1d5db 12px)}
  </style>
</head>
<body class="bg-gradient-to-br from-brand-50 via-white to-sky-50 text-gray-900 min-h-screen flex flex-col">
<header class="bg-brand-800 text-white shadow-lg sticky top-0 z-40">
  <div class="max-w-5xl mx-auto px-4 py-3 flex items-center justify-between">
    <a href="/" class="flex items-center gap-2">
      <div class="w-9 h-9 rounded-lg bg-brand-500 flex items-center justify-center font-black text-lg shadow">A</div>
      <div><div class="font-bold text-lg leading-tight">Agay Ay</div>
      <div class="text-[10px] uppercase tracking-widest text-brand-200">Pickleball Courts</div></div>
    </a>
    <nav class="flex items-center gap-1 sm:gap-3 text-sm">
      <a href="/" class="px-3 py-1.5 rounded-lg hover:bg-brand-700">Book</a>
      <a href="/calendar" class="px-3 py-1.5 rounded-lg hover:bg-brand-700">Calendar</a>
      <a href="/lookup" class="px-3 py-1.5 rounded-lg hover:bg-brand-700">My Bookings</a>
      <a href="/admin" class="px-3 py-1.5 rounded-lg text-brand-200 text-xs hover:bg-brand-700/60">Admin</a>
    </nav>
  </div>
</header>
<main class="flex-1 max-w-5xl w-full mx-auto px-4 py-6">
  {% with messages = get_flashed_messages(with_categories=true) %}
  {% if messages %}{% for cat, msg in messages %}
  <div class="mb-4 p-3 rounded-lg text-sm {{ 'bg-red-100 text-red-800 border-red-200' if cat=='error' else 'bg-green-100 text-green-800 border-green-200' }} border">{{ msg }}</div>
  {% endfor %}{% endif %}{% endwith %}
  {% block content %}{% endblock %}
</main>
<footer class="bg-brand-900 text-brand-100 text-center text-sm py-6 mt-auto">
  <div class="max-w-5xl mx-auto px-4">
    <p class="font-medium">{{ settings.site_name if settings else 'Agay Ay Pickleball Courts' }}</p>
    <p class="text-brand-300 text-xs mt-1">
      ₱{{ settings.rate_under_2h if settings else 250 }}/hr · ₱{{ settings.rate_2h_plus if settings else 200 }}/hr for 2+ hours
      {% if settings and settings.open_time %} · Open {{ settings.open_time }}–{{ settings.close_time }}{% endif %}
    </p>
  </div>
</footer>
{% block scripts %}{% endblock %}
</body></html>
"""

# ═══════════════════════════════════════════════════════════════
# PAGE TEMPLATES
# ═══════════════════════════════════════════════════════════════
INDEX_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="grid lg:grid-cols-5 gap-6">
  <div class="lg:col-span-3 bg-white rounded-2xl shadow-sm border border-brand-100 p-6">
    <h1 class="text-2xl font-bold text-brand-900 mb-1">Book a Court</h1>
    <p class="text-gray-500 text-sm mb-6">Flexible times · Open every day · No account needed</p>
    <form id="bookingForm" class="space-y-5">
      <div>
        <label class="block text-sm font-semibold mb-2">Select Court</label>
        <div class="grid grid-cols-2 gap-3">
          {% for court in courts %}
          <label class="flex items-center gap-3 p-4 border-2 rounded-xl cursor-pointer hover:border-brand-400 has-[:checked]:border-brand-600 has-[:checked]:bg-brand-50 {% if court.is_maintenance %}opacity-60{% endif %}">
            <input type="radio" name="court_id" value="{{ court.id }}" class="text-brand-600"
                   {% if loop.first and not court.is_maintenance %}checked{% endif %}
                   {% if court.is_maintenance %}disabled{% endif %} required>
            <div><span class="font-semibold">{{ court.name }}</span>
              {% if court.is_maintenance %}<span class="block text-xs text-amber-600">Under maintenance</span>{% endif %}
            </div>
          </label>
          {% endfor %}
        </div>
      </div>
      <div class="grid sm:grid-cols-3 gap-4">
        <div><label class="block text-sm font-semibold mb-1">Date</label>
          <input type="date" id="date" required class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></div>
        <div><label class="block text-sm font-semibold mb-1">Start</label>
          <input type="time" id="start_time" required class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></div>
        <div><label class="block text-sm font-semibold mb-1">End</label>
          <input type="time" id="end_time" required class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></div>
      </div>
      <div id="priceBox" class="hidden rounded-xl bg-gradient-to-r from-brand-50 to-emerald-50 border border-brand-200 p-4">
        <div class="flex justify-between items-center"><span class="text-sm text-gray-600">Total</span>
          <span id="priceDisplay" class="text-2xl font-bold text-brand-700">—</span></div>
        <p id="priceDetail" class="text-xs text-gray-500 mt-1"></p>
      </div>
      <div id="bookedSlots" class="hidden">
        <p class="text-sm font-medium mb-2">Already taken / blocked this day:</p>
        <ul id="bookedList" class="text-sm space-y-1 bg-gray-50 rounded-xl p-3 border"></ul>
      </div>
      <div>
        <label class="block text-sm font-semibold mb-1">Gmail or PH mobile</label>
        <input type="text" id="contact" required placeholder="you@gmail.com or 09XXXXXXXXX"
               class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500">
        <p class="text-xs text-gray-400 mt-1">Used to find & manage your booking</p>
      </div>
      <div class="grid sm:grid-cols-2 gap-4">
        <div><label class="block text-sm font-semibold mb-1">Name (optional)</label>
          <input type="text" id="customer_name" placeholder="Your name" class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></div>
        <div><label class="block text-sm font-semibold mb-1">Payment preference</label>
          <select id="payment_method" class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500">
            <option value="on_site">Pay on site (Cash / GCash / Maya)</option>
            <option value="gcash">GCash (pay later)</option>
            <option value="maya">Maya (pay later)</option>
            <option value="stripe">Card (placeholder)</option>
          </select></div>
      </div>
      <div><label class="block text-sm font-semibold mb-1">Notes (optional)</label>
        <textarea id="notes" rows="2" placeholder="Any special requests?" class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></textarea></div>
      <button type="submit" id="submitBtn" class="w-full bg-brand-600 hover:bg-brand-700 text-white font-semibold py-3.5 rounded-xl transition disabled:opacity-50">Confirm Booking</button>
    </form>
    <div id="result" class="hidden mt-5 p-4 rounded-xl"></div>
  </div>
  <div class="lg:col-span-2 space-y-4">
    <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
      <h2 class="font-bold text-brand-900 mb-3">Pricing</h2>
      <ul class="space-y-2 text-sm">
        <li class="flex justify-between"><span>Under 2 hours</span><span class="font-semibold">₱{{ settings.rate_under_2h }}/hr</span></li>
        <li class="flex justify-between"><span>2 hours or more</span><span class="font-semibold text-brand-600">₱{{ settings.rate_2h_plus }}/hr</span></li>
        <li class="flex justify-between text-gray-500"><span>Minimum</span><span>{{ settings.min_hours }} hr</span></li>
      </ul>
    </div>
    <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
      <h2 class="font-bold text-brand-900 mb-3">Hours</h2>
      <p class="text-sm">Open daily <strong>{{ settings.open_time }} – {{ settings.close_time }}</strong></p>
    </div>
    <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
      <h2 class="font-bold text-brand-900 mb-3">Payment</h2>
      <p class="text-sm text-gray-600">{{ settings.payment_note }}</p>
    </div>
    <a href="/calendar" class="block text-center bg-brand-50 hover:bg-brand-100 text-brand-800 font-medium py-3 rounded-xl border border-brand-200">View Week Calendar →</a>
  </div>
</div>
{% endblock %}
""").replace('{% block scripts %}{% endblock %}', """
{% block scripts %}
<script>
const dateInput=document.getElementById('date'),startInput=document.getElementById('start_time'),endInput=document.getElementById('end_time');
const priceBox=document.getElementById('priceBox'),priceDisplay=document.getElementById('priceDisplay'),priceDetail=document.getElementById('priceDetail');
const bookedSlots=document.getElementById('bookedSlots'),bookedList=document.getElementById('bookedList');
const form=document.getElementById('bookingForm'),resultDiv=document.getElementById('result'),submitBtn=document.getElementById('submitBtn');
const today=new Date().toISOString().split('T')[0];
dateInput.min=today;dateInput.value=today;
function getCourt(){return document.querySelector('input[name="court_id"]:checked')?.value}
function dt(d,t){return d+'T'+t+':00'}
async function updatePrice(){
  if(!dateInput.value||!startInput.value||!endInput.value){priceBox.classList.add('hidden');return}
  const res=await fetch('/api/calculate-price',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({start:dt(dateInput.value,startInput.value),end:dt(dateInput.value,endInput.value)})});
  const data=await res.json();priceBox.classList.remove('hidden');
  if(data.error){priceDisplay.textContent='—';priceDetail.textContent=data.error;priceDetail.classList.add('text-red-600')}
  else{priceDisplay.textContent='₱'+Number(data.total_price).toLocaleString();priceDetail.textContent=data.message;priceDetail.classList.remove('text-red-600')}
}
async function loadSlots(){
  const cid=getCourt(),d=dateInput.value;if(!cid||!d){bookedSlots.classList.add('hidden');return}
  const res=await fetch('/api/availability?court_id='+cid+'&date='+d);const data=await res.json();
  const items=[];
  (data.booked||[]).forEach(s=>items.push('<li class="text-brand-700">• Booked '+s.start_time+'–'+s.end_time+'</li>'));
  (data.blocks||[]).forEach(s=>items.push('<li class="text-red-600">• Blocked '+s.start_time+'–'+s.end_time+' ('+s.reason+')</li>'));
  if(data.is_maintenance)items.push('<li class="text-amber-600 font-medium">• Court under full maintenance</li>');
  if(items.length){bookedList.innerHTML=items.join('');bookedSlots.classList.remove('hidden')}else bookedSlots.classList.add('hidden');
}
dateInput.onchange=()=>{updatePrice();loadSlots()};startInput.onchange=updatePrice;endInput.onchange=updatePrice;
document.querySelectorAll('input[name="court_id"]').forEach(r=>r.onchange=loadSlots);loadSlots();
form.onsubmit=async e=>{
  e.preventDefault();resultDiv.classList.add('hidden');submitBtn.disabled=true;submitBtn.textContent='Booking...';
  const payload={court_id:parseInt(getCourt()),start:dt(dateInput.value,startInput.value),end:dt(dateInput.value,endInput.value),
    contact:document.getElementById('contact').value.trim(),customer_name:document.getElementById('customer_name').value.trim(),
    notes:document.getElementById('notes').value.trim(),payment_method:document.getElementById('payment_method').value};
  try{
    const res=await fetch('/api/book',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const data=await res.json();resultDiv.classList.remove('hidden');
    if(data.success){
      resultDiv.className='mt-5 p-5 rounded-xl bg-green-50 border border-green-200 text-green-900';
      resultDiv.innerHTML='<p class="font-bold text-lg">✅ '+data.message+'</p><div class="mt-3 text-sm space-y-1"><p><strong>'+data.booking.court_name+
        '</strong></p><p>'+new Date(data.booking.start_dt).toLocaleString()+' → '+new Date(data.booking.end_dt).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})+
        '</p><p>Total: <strong>₱'+data.booking.total_price+'</strong> ('+data.booking.hours+' hrs)</p><p class="text-gray-600 mt-2">'+(data.payment_note||'')+
        '</p><p class="mt-3 text-xs">Use your contact on <a href="/lookup" class="underline">My Bookings</a> to manage it.</p></div>';
      form.reset();dateInput.value=today;loadSlots();priceBox.classList.add('hidden');
    }else{resultDiv.className='mt-5 p-4 rounded-xl bg-red-50 border border-red-200 text-red-800';resultDiv.textContent=data.error||'Failed'}
  }catch(err){resultDiv.classList.remove('hidden');resultDiv.className='mt-5 p-4 rounded-xl bg-red-50 border border-red-200 text-red-800';resultDiv.textContent='Network error'}
  finally{submitBtn.disabled=false;submitBtn.textContent='Confirm Booking'}
};
</script>
{% endblock %}
""")

CALENDAR_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
  <div class="flex flex-wrap items-center justify-between gap-3 mb-5">
    <h1 class="text-xl font-bold text-brand-900">Week Calendar</h1>
    <div class="flex items-center gap-2">
      <button id="prevWeek" class="px-3 py-1.5 rounded-lg border hover:bg-gray-50 text-sm">← Prev</button>
      <span id="weekLabel" class="font-medium text-sm min-w-[140px] text-center"></span>
      <button id="nextWeek" class="px-3 py-1.5 rounded-lg border hover:bg-gray-50 text-sm">Next →</button>
      <button id="todayBtn" class="px-3 py-1.5 rounded-lg bg-brand-100 text-brand-800 text-sm font-medium">Today</button>
    </div>
  </div>
  <div class="flex gap-4 text-xs mb-4 flex-wrap">
    <span class="flex items-center gap-1"><span class="w-3 h-3 rounded slot-booked"></span> Booked</span>
    <span class="flex items-center gap-1"><span class="w-3 h-3 rounded slot-blocked"></span> Blocked</span>
    <span class="flex items-center gap-1"><span class="w-3 h-3 rounded bg-amber-200"></span> Maintenance</span>
  </div>
  <div id="calendarGrid" class="overflow-x-auto"><p class="text-gray-500 text-sm">Loading...</p></div>
</div>
{% endblock %}
""").replace('{% block scripts %}{% endblock %}', """
{% block scripts %}
<script>
let weekStart=null;
function toMonday(d){const day=d.getDay();const diff=d.getDate()-day+(day===0?-6:1);return new Date(d.setDate(diff))}
function fmt(d){return d.toISOString().split('T')[0]}
function addDays(d,n){const x=new Date(d);x.setDate(x.getDate()+n);return x}
async function loadWeek(){
  if(!weekStart)weekStart=toMonday(new Date());
  const end=addDays(weekStart,6);
  document.getElementById('weekLabel').textContent=weekStart.toLocaleDateString(undefined,{month:'short',day:'numeric'})+' – '+end.toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});
  const res=await fetch('/api/week?start='+fmt(weekStart));const data=await res.json();renderGrid(data);
}
function renderGrid(data){
  const courts=data.courts||[],days=[];for(let i=0;i<7;i++)days.push(addDays(weekStart,i));
  let html='<div class="min-w-[700px]"><div class="grid grid-cols-8 gap-1 text-xs font-medium text-gray-500 mb-1"><div class="p-1">Court</div>';
  days.forEach(d=>{html+='<div class="p-1 text-center '+(d.toDateString()===new Date().toDateString()?'text-brand-700 font-bold':'')+'">'+d.toLocaleDateString(undefined,{weekday:'short'})+'<br>'+d.getDate()+'</div>'});
  html+='</div>';
  courts.forEach(court=>{
    html+='<div class="grid grid-cols-8 gap-1 mb-2 items-stretch"><div class="p-2 text-sm font-semibold bg-gray-50 rounded-lg flex items-center">'+court.name+(court.is_maintenance?' <span class="ml-1 text-[10px] text-amber-600">M</span>':'')+'</div>';
    days.forEach(day=>{
      const ds=fmt(day);
      const bks=(data.bookings||[]).filter(b=>b.court_id===court.id&&b.start.startsWith(ds));
      const bls=(data.blocks||[]).filter(b=>(b.court_id===court.id||b.court_id===null)&&b.start.startsWith(ds));
      let cell='';
      if(court.is_maintenance)cell='<div class="h-full min-h-[48px] rounded-lg slot-maintenance text-[10px] p-1 text-center text-gray-500">Maint.</div>';
      else if(bks.length||bls.length){
        cell='<div class="space-y-0.5 min-h-[48px]">';
        bks.forEach(b=>{cell+='<div class="slot-booked rounded px-1 py-0.5 text-[10px] text-brand-900 truncate">'+b.start.slice(11,16)+'–'+b.end.slice(11,16)+'</div>'});
        bls.forEach(b=>{cell+='<div class="slot-blocked rounded px-1 py-0.5 text-[10px] text-red-900 truncate">'+b.start.slice(11,16)+'–'+b.end.slice(11,16)+'</div>'});
        cell+='</div>';
      }else cell='<div class="h-full min-h-[48px] rounded-lg bg-gray-50 border border-dashed border-gray-200"></div>';
      html+='<div>'+cell+'</div>';
    });
    html+='</div>';
  });
  html+='</div>';document.getElementById('calendarGrid').innerHTML=html;
}
document.getElementById('prevWeek').onclick=()=>{weekStart=addDays(weekStart,-7);loadWeek()};
document.getElementById('nextWeek').onclick=()=>{weekStart=addDays(weekStart,7);loadWeek()};
document.getElementById('todayBtn').onclick=()=>{weekStart=toMonday(new Date());loadWeek()};
loadWeek();
</script>
{% endblock %}
""")

LOOKUP_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="max-w-xl mx-auto bg-white rounded-2xl shadow-sm border border-brand-100 p-6">
  <h1 class="text-2xl font-bold text-brand-900 mb-1">My Bookings</h1>
  <p class="text-gray-500 text-sm mb-6">Enter the same Gmail or mobile you used when booking.</p>
  <div class="flex gap-2 mb-6">
    <input type="text" id="lookupContact" placeholder="you@gmail.com or 09XXXXXXXXX" class="flex-1 border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500">
    <button id="lookupBtn" class="bg-brand-600 hover:bg-brand-700 text-white font-medium px-5 py-2.5 rounded-xl">Find</button>
  </div>
  <div id="lookupResult" class="space-y-3"></div>
</div>
{% endblock %}
""").replace('{% block scripts %}{% endblock %}', """
{% block scripts %}
<script>
const contactInput=document.getElementById('lookupContact'),lookupBtn=document.getElementById('lookupBtn'),resultDiv=document.getElementById('lookupResult');
async function loadBookings(){
  const contact=contactInput.value.trim();if(!contact)return;
  resultDiv.innerHTML='<p class="text-gray-500 text-sm">Loading...</p>';
  try{
    const res=await fetch('/api/my-bookings?contact='+encodeURIComponent(contact));const data=await res.json();
    if(data.error){resultDiv.innerHTML='<p class="text-red-600 text-sm">'+data.error+'</p>';return}
    if(!data.bookings.length){resultDiv.innerHTML='<p class="text-gray-500 text-sm">No upcoming bookings found.</p>';return}
    resultDiv.innerHTML=data.bookings.map(b=>`<div class="border border-brand-100 rounded-xl p-4 bg-brand-50/50" id="booking-${b.id}">
      <div class="flex justify-between items-start gap-3"><div>
        <p class="font-semibold text-brand-900">${b.court_name} · #${b.id}</p>
        <p class="text-sm text-gray-600 mt-1">${new Date(b.start_dt).toLocaleString()} → ${new Date(b.end_dt).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})}</p>
        <p class="text-sm mt-1">₱${b.total_price} · ${b.hours} hrs · <span class="capitalize">${b.payment_status}</span></p>
        ${b.customer_name?'<p class="text-xs text-gray-500 mt-0.5">'+b.customer_name+'</p>':''}
      </div>
      <button onclick="cancelBooking(${b.id})" class="text-xs text-red-600 hover:bg-red-50 border border-red-200 px-3 py-1.5 rounded-lg shrink-0">Cancel</button>
      </div></div>`).join('');
  }catch(e){resultDiv.innerHTML='<p class="text-red-600 text-sm">Network error</p>'}
}
async function cancelBooking(id){
  if(!confirm('Cancel this booking?'))return;
  const res=await fetch('/api/cancel/'+id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({contact:contactInput.value.trim()})});
  const data=await res.json();
  if(data.success){document.getElementById('booking-'+id)?.remove();if(!resultDiv.children.length)resultDiv.innerHTML='<p class="text-gray-500 text-sm">No upcoming bookings left.</p>'}
  else alert(data.error||'Cancel failed');
}
lookupBtn.onclick=loadBookings;contactInput.onkeydown=e=>{if(e.key==='Enter')loadBookings()};
</script>
{% endblock %}
""")

ADMIN_LOGIN_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="max-w-sm mx-auto bg-white rounded-2xl shadow-sm border border-brand-100 p-6">
  <h1 class="text-xl font-bold text-brand-900 mb-4">Admin Login</h1>
  <form method="POST" class="space-y-4">
    <div><label class="block text-sm font-medium mb-1">Password</label>
      <input type="password" name="password" required autofocus class="w-full border rounded-xl px-3 py-2.5 focus:ring-2 focus:ring-brand-500"></div>
    <button type="submit" class="w-full bg-brand-600 hover:bg-brand-700 text-white font-medium py-2.5 rounded-xl">Login</button>
  </form>
  <p class="text-xs text-gray-400 mt-4">Default: agayay2026</p>
</div>
{% endblock %}
""")

ADMIN_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="flex flex-wrap justify-between items-center gap-3 mb-6">
  <h1 class="text-2xl font-bold text-brand-900">Admin Dashboard</h1>
  <div class="flex flex-wrap gap-2 text-sm">
    <a href="/admin/settings" class="px-3 py-1.5 rounded-lg border hover:bg-gray-50">Settings & Prices</a>
    <a href="/admin/courts" class="px-3 py-1.5 rounded-lg border hover:bg-gray-50">Courts</a>
    <a href="/admin/blocks" class="px-3 py-1.5 rounded-lg border hover:bg-gray-50">Block Times</a>
    <a href="/admin/export" class="px-3 py-1.5 rounded-lg bg-brand-100 text-brand-800 font-medium">Export CSV</a>
    <a href="/admin/logout" class="px-3 py-1.5 rounded-lg text-red-600 hover:bg-red-50">Logout</a>
  </div>
</div>
<div class="grid md:grid-cols-2 gap-5 mb-6">
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
    <h2 class="font-semibold text-brand-900 mb-3">Today</h2>
    {% if today_bookings %}
    <ul class="space-y-2 text-sm">{% for b in today_bookings %}
      <li class="border-b border-gray-100 pb-2 last:border-0">
        <span class="font-medium">{{ b.court.name }}</span> {{ b.start_dt.strftime('%H:%M') }}–{{ b.end_dt.strftime('%H:%M') }} · ₱{{ b.total_price }}
        <span class="text-xs capitalize text-gray-500">({{ b.payment_status }})</span><br>
        <span class="text-gray-500">{{ b.contact }}{% if b.customer_name %} · {{ b.customer_name }}{% endif %}</span>
      </li>{% endfor %}</ul>
    {% else %}<p class="text-gray-500 text-sm">No bookings today.</p>{% endif %}
  </div>
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
    <h2 class="font-semibold text-brand-900 mb-3">Courts</h2>
    <ul class="space-y-2 text-sm">{% for c in courts %}
      <li class="flex justify-between"><span>{{ c.name }}</span>
        <span class="text-xs">{% if not c.is_active %}<span class="text-red-600">Inactive</span>
        {% elif c.is_maintenance %}<span class="text-amber-600">Maintenance</span>
        {% else %}<span class="text-green-600">Active</span>{% endif %}</span></li>{% endfor %}</ul>
  </div>
</div>
{% if blocks %}
<div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5 mb-6">
  <h2 class="font-semibold text-brand-900 mb-3">Active / Upcoming Blocks</h2>
  <ul class="text-sm space-y-1">{% for bl in blocks %}
    <li>{% if bl.court %}{{ bl.court.name }}{% else %}All courts{% endif %} · {{ bl.start_dt.strftime('%b %d %H:%M') }}–{{ bl.end_dt.strftime('%H:%M') }} · <span class="text-gray-500">{{ bl.reason }}</span></li>
  {% endfor %}</ul>
</div>
{% endif %}
<div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
  <h2 class="font-semibold text-brand-900 mb-4">Upcoming Bookings</h2>
  {% if upcoming %}
  <div class="overflow-x-auto"><table class="w-full text-sm">
    <thead><tr class="text-left text-gray-500 border-b">
      <th class="py-2 pr-2">#</th><th class="py-2 pr-2">Court</th><th class="py-2 pr-2">When</th>
      <th class="py-2 pr-2">Contact</th><th class="py-2 pr-2">Total</th><th class="py-2 pr-2">Pay</th><th class="py-2">Actions</th>
    </tr></thead><tbody>
    {% for b in upcoming %}
    <tr class="border-b last:border-0">
      <td class="py-2 pr-2">{{ b.id }}</td><td class="py-2 pr-2">{{ b.court.name }}</td>
      <td class="py-2 pr-2 whitespace-nowrap">{{ b.start_dt.strftime('%b %d %H:%M') }}–{{ b.end_dt.strftime('%H:%M') }} <span class="text-gray-400">({{ b.hours }}h)</span></td>
      <td class="py-2 pr-2">{{ b.contact }}{% if b.customer_name %}<br><span class="text-gray-500 text-xs">{{ b.customer_name }}</span>{% endif %}</td>
      <td class="py-2 pr-2">₱{{ b.total_price }}</td><td class="py-2 pr-2 capitalize text-xs">{{ b.payment_status }}</td>
      <td class="py-2 space-x-1 whitespace-nowrap">
        {% if b.payment_status != 'paid' %}
        <form method="POST" action="/admin/mark-paid/{{ b.id }}" class="inline"><button class="text-xs text-brand-700 hover:underline">Mark paid</button></form>
        {% endif %}
        <form method="POST" action="/admin/cancel/{{ b.id }}" class="inline" onsubmit="return confirm('Cancel #{{ b.id }}?')">
          <button class="text-xs text-red-600 hover:underline">Cancel</button></form>
      </td>
    </tr>{% endfor %}
    </tbody></table></div>
  {% else %}<p class="text-gray-500 text-sm">No upcoming bookings.</p>{% endif %}
</div>
{% endblock %}
""")

ADMIN_SETTINGS_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="max-w-lg mx-auto">
  <div class="flex items-center justify-between mb-4">
    <h1 class="text-xl font-bold text-brand-900">Settings & Pricing</h1>
    <a href="/admin" class="text-sm text-brand-600 hover:underline">← Dashboard</a>
  </div>
  <form method="POST" class="bg-white rounded-2xl shadow-sm border border-brand-100 p-6 space-y-4">
    <div class="grid grid-cols-2 gap-4">
      <div><label class="block text-sm font-medium mb-1">Rate under 2 hrs (₱)</label>
        <input type="number" step="0.01" name="rate_under_2h" value="{{ settings.rate_under_2h }}" required class="w-full border rounded-xl px-3 py-2"></div>
      <div><label class="block text-sm font-medium mb-1">Rate 2+ hrs (₱)</label>
        <input type="number" step="0.01" name="rate_2h_plus" value="{{ settings.rate_2h_plus }}" required class="w-full border rounded-xl px-3 py-2"></div>
    </div>
    <div class="grid grid-cols-2 gap-4">
      <div><label class="block text-sm font-medium mb-1">Open time</label>
        <input type="time" name="open_time" value="{{ settings.open_time }}" required class="w-full border rounded-xl px-3 py-2"></div>
      <div><label class="block text-sm font-medium mb-1">Close time</label>
        <input type="time" name="close_time" value="{{ settings.close_time }}" required class="w-full border rounded-xl px-3 py-2"></div>
    </div>
    <div><label class="block text-sm font-medium mb-1">Minimum hours</label>
      <input type="number" step="0.25" name="min_hours" value="{{ settings.min_hours }}" required class="w-full border rounded-xl px-3 py-2"></div>
    <div><label class="block text-sm font-medium mb-1">Site name</label>
      <input type="text" name="site_name" value="{{ settings.site_name }}" class="w-full border rounded-xl px-3 py-2"></div>
    <div class="grid grid-cols-2 gap-4">
      <div><label class="block text-sm font-medium mb-1">Contact phone</label>
        <input type="text" name="contact_phone" value="{{ settings.contact_phone or '' }}" class="w-full border rounded-xl px-3 py-2"></div>
      <div><label class="block text-sm font-medium mb-1">Contact email</label>
        <input type="email" name="contact_email" value="{{ settings.contact_email or '' }}" class="w-full border rounded-xl px-3 py-2"></div>
    </div>
    <div><label class="block text-sm font-medium mb-1">Payment note</label>
      <textarea name="payment_note" rows="3" class="w-full border rounded-xl px-3 py-2">{{ settings.payment_note }}</textarea></div>
    <button type="submit" class="w-full bg-brand-600 hover:bg-brand-700 text-white font-medium py-2.5 rounded-xl">Save Settings</button>
  </form>
</div>
{% endblock %}
""")

ADMIN_COURTS_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="max-w-lg mx-auto">
  <div class="flex items-center justify-between mb-4">
    <h1 class="text-xl font-bold text-brand-900">Manage Courts</h1>
    <a href="/admin" class="text-sm text-brand-600 hover:underline">← Dashboard</a>
  </div>
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5 mb-5">
    <h2 class="font-semibold mb-3">Add Court</h2>
    <form method="POST" class="flex gap-2">
      <input type="hidden" name="action" value="add">
      <input type="text" name="name" placeholder="Court 3" required class="flex-1 border rounded-xl px-3 py-2">
      <button type="submit" class="bg-brand-600 text-white px-4 py-2 rounded-xl font-medium">Add</button>
    </form>
  </div>
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
    <h2 class="font-semibold mb-3">Existing Courts</h2>
    <ul class="space-y-3">{% for c in courts %}
      <li class="flex items-center justify-between gap-2 border-b border-gray-100 pb-3 last:border-0">
        <div><span class="font-medium">{{ c.name }}</span>
          <span class="text-xs ml-2">{% if not c.is_active %}<span class="text-red-600">Inactive</span>
          {% elif c.is_maintenance %}<span class="text-amber-600">Maintenance</span>
          {% else %}<span class="text-green-600">Active</span>{% endif %}</span></div>
        <div class="flex gap-2 text-xs">
          <form method="POST"><input type="hidden" name="action" value="toggle"><input type="hidden" name="court_id" value="{{ c.id }}">
            <button class="px-2 py-1 border rounded-lg hover:bg-gray-50">{{ 'Activate' if not c.is_active else 'Deactivate' }}</button></form>
          <form method="POST"><input type="hidden" name="action" value="maintenance"><input type="hidden" name="court_id" value="{{ c.id }}">
            <button class="px-2 py-1 border rounded-lg hover:bg-amber-50">{{ 'End Maint.' if c.is_maintenance else 'Maintenance' }}</button></form>
        </div>
      </li>{% endfor %}
    </ul>
  </div>
</div>
{% endblock %}
""")

ADMIN_BLOCKS_TPL = BASE.replace('{% block content %}{% endblock %}', """
{% block content %}
<div class="max-w-xl mx-auto">
  <div class="flex items-center justify-between mb-4">
    <h1 class="text-xl font-bold text-brand-900">Block Times / Maintenance</h1>
    <a href="/admin" class="text-sm text-brand-600 hover:underline">← Dashboard</a>
  </div>
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5 mb-5">
    <h2 class="font-semibold mb-3">Add Block</h2>
    <form method="POST" class="space-y-3">
      <input type="hidden" name="action" value="add">
      <div><label class="block text-sm font-medium mb-1">Court (blank = all)</label>
        <select name="court_id" class="w-full border rounded-xl px-3 py-2">
          <option value="">All courts</option>
          {% for c in courts %}<option value="{{ c.id }}">{{ c.name }}</option>{% endfor %}
        </select></div>
      <div class="grid grid-cols-2 gap-3">
        <div><label class="block text-sm font-medium mb-1">Start</label>
          <input type="datetime-local" name="start" required class="w-full border rounded-xl px-3 py-2"></div>
        <div><label class="block text-sm font-medium mb-1">End</label>
          <input type="datetime-local" name="end" required class="w-full border rounded-xl px-3 py-2"></div>
      </div>
      <div><label class="block text-sm font-medium mb-1">Reason</label>
        <input type="text" name="reason" value="Maintenance" class="w-full border rounded-xl px-3 py-2"></div>
      <button type="submit" class="w-full bg-brand-600 text-white font-medium py-2.5 rounded-xl">Add Block</button>
    </form>
  </div>
  <div class="bg-white rounded-2xl shadow-sm border border-brand-100 p-5">
    <h2 class="font-semibold mb-3">Existing Blocks</h2>
    {% if blocks %}
    <ul class="space-y-3 text-sm">{% for bl in blocks %}
      <li class="flex justify-between items-start gap-2 border-b border-gray-100 pb-2">
        <div><span class="font-medium">{% if bl.court %}{{ bl.court.name }}{% else %}All courts{% endif %}</span><br>
          {{ bl.start_dt.strftime('%Y-%m-%d %H:%M') }} → {{ bl.end_dt.strftime('%H:%M') }}<br>
          <span class="text-gray-500">{{ bl.reason }}</span></div>
        <form method="POST"><input type="hidden" name="action" value="delete"><input type="hidden" name="block_id" value="{{ bl.id }}">
          <button class="text-red-600 text-xs hover:underline">Remove</button></form>
      </li>{% endfor %}</ul>
    {% else %}<p class="text-gray-500 text-sm">No blocks yet.</p>{% endif %}
  </div>
</div>
{% endblock %}
""")

# ═══════════════════════════════════════════════════════════════
# ROUTES
# ═══════════════════════════════════════════════════════════════
@app.route('/')
def index():
    courts = Court.query.filter_by(is_active=True).all()
    return render_template_string(INDEX_TPL, courts=courts, settings=get_settings())

@app.route('/calendar')
def calendar_view():
    return render_template_string(CALENDAR_TPL, settings=get_settings())

@app.route('/lookup')
def lookup():
    return render_template_string(LOOKUP_TPL, settings=get_settings())

@app.route('/api/week')
def api_week():
    start_str = request.args.get('start')
    try:
        start_date = datetime.strptime(start_str, '%Y-%m-%d').date() if start_str else date.today()
    except ValueError:
        start_date = date.today()
    start_date = start_date - timedelta(days=start_date.weekday())
    end_date = start_date + timedelta(days=7)
    start_dt = datetime.combine(start_date, time.min)
    end_dt = datetime.combine(end_date, time.min)
    bookings = Booking.query.filter(
        Booking.status.in_(['confirmed', 'pending_payment']),
        Booking.start_dt < end_dt, Booking.end_dt > start_dt).all()
    blocks = TimeBlock.query.filter(TimeBlock.start_dt < end_dt, TimeBlock.end_dt > start_dt).all()
    courts = Court.query.filter_by(is_active=True).all()
    return jsonify({
        'week_start': start_date.isoformat(),
        'courts': [{'id': c.id, 'name': c.name, 'is_maintenance': c.is_maintenance} for c in courts],
        'bookings': [{'id': b.id, 'court_id': b.court_id, 'start': b.start_dt.isoformat(),
                      'end': b.end_dt.isoformat(), 'title': b.customer_name or b.contact[:15],
                      'status': b.status, 'payment_status': b.payment_status} for b in bookings],
        'blocks': [{'id': bl.id, 'court_id': bl.court_id, 'start': bl.start_dt.isoformat(),
                    'end': bl.end_dt.isoformat(), 'reason': bl.reason} for bl in blocks]
    })

@app.route('/api/availability')
def api_availability():
    court_id = request.args.get('court_id', type=int)
    date_str = request.args.get('date')
    if not court_id or not date_str:
        return jsonify({'error': 'court_id and date required'}), 400
    try:
        day = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'Invalid date'}), 400
    start_of_day = datetime.combine(day, time.min)
    end_of_day = datetime.combine(day, time.max)
    bookings = Booking.query.filter(
        Booking.court_id == court_id, Booking.status.in_(['confirmed', 'pending_payment']),
        Booking.start_dt < end_of_day, Booking.end_dt > start_of_day).order_by(Booking.start_dt).all()
    blocks = TimeBlock.query.filter(
        TimeBlock.start_dt < end_of_day, TimeBlock.end_dt > start_of_day,
        db.or_(TimeBlock.court_id == court_id, TimeBlock.court_id.is_(None))).all()
    court = Court.query.get(court_id)
    settings = get_settings()
    return jsonify({
        'booked': [{'id': b.id, 'start': b.start_dt.isoformat(), 'end': b.end_dt.isoformat(),
                    'start_time': b.start_dt.strftime('%H:%M'), 'end_time': b.end_dt.strftime('%H:%M')} for b in bookings],
        'blocks': [{'start_time': bl.start_dt.strftime('%H:%M'), 'end_time': bl.end_dt.strftime('%H:%M'),
                    'reason': bl.reason} for bl in blocks],
        'is_maintenance': court.is_maintenance if court else False,
        'open_time': settings.open_time, 'close_time': settings.close_time
    })

@app.route('/api/calculate-price', methods=['POST'])
def api_calculate_price():
    data = request.get_json() or {}
    try:
        start_dt = datetime.fromisoformat(data.get('start'))
        end_dt = datetime.fromisoformat(data.get('end'))
        hours, rate, total = calculate_price(start_dt, end_dt)
        return jsonify({'hours': hours, 'rate_per_hour': float(rate), 'total_price': float(total),
                        'message': f'₱{rate}/hr × {hours} hrs = ₱{total}'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/book', methods=['POST'])
def api_book():
    data = request.get_json() or {}
    try:
        court_id = int(data.get('court_id'))
        start_dt = datetime.fromisoformat(data.get('start'))
        end_dt = datetime.fromisoformat(data.get('end'))
        contact = (data.get('contact') or '').strip()
        customer_name = (data.get('customer_name') or '').strip() or None
        notes = (data.get('notes') or '').strip() or None
        payment_method = (data.get('payment_method') or 'on_site').strip()
        court = Court.query.get(court_id)
        if not court or not court.is_active:
            return jsonify({'error': 'Invalid court'}), 400
        if court.is_maintenance:
            return jsonify({'error': 'This court is under maintenance'}), 400
        settings = get_settings()
        if start_dt < datetime.now() - timedelta(minutes=5):
            return jsonify({'error': 'Cannot book in the past'}), 400
        if not is_within_opening_hours(start_dt, end_dt, settings):
            return jsonify({'error': f'Bookings only allowed between {settings.open_time} and {settings.close_time}'}), 400
        hours, rate, total = calculate_price(start_dt, end_dt, settings)
        if is_valid_email(contact):
            contact_type, normalized = 'email', contact.lower()
        elif is_valid_ph_phone(contact):
            contact_type, normalized = 'phone', normalize_phone(contact)
        else:
            return jsonify({'error': 'Please enter a valid Gmail/email or PH mobile (+63 / 09xx)'}), 400
        if check_overlap(court_id, start_dt, end_dt):
            return jsonify({'error': 'This time slot overlaps with an existing booking'}), 409
        blocked = check_blocked(court_id, start_dt, end_dt)
        if blocked:
            return jsonify({'error': f'Time blocked: {blocked.reason}'}), 409
        if payment_method in ('gcash', 'maya', 'stripe'):
            status, pay_status = 'pending_payment', 'unpaid'
        else:
            status, pay_status, payment_method = 'confirmed', 'unpaid', 'on_site'
        booking = Booking(court_id=court_id, start_dt=start_dt, end_dt=end_dt, contact=normalized,
                          contact_type=contact_type, customer_name=customer_name, hours=hours,
                          rate_per_hour=rate, total_price=total, status=status,
                          payment_status=pay_status, payment_method=payment_method, notes=notes)
        db.session.add(booking)
        db.session.commit()
        try: send_confirmation(booking)
        except: pass
        return jsonify({'success': True, 'booking': booking.to_dict(),
                        'message': f'Booking confirmed! Reference #{booking.id}',
                        'payment_note': settings.payment_note})
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Server error: {str(e)}'}), 500

@app.route('/api/my-bookings')
def api_my_bookings():
    contact = (request.args.get('contact') or '').strip()
    if not contact: return jsonify({'error': 'Contact required'}), 400
    if is_valid_email(contact): normalized = contact.lower()
    elif is_valid_ph_phone(contact): normalized = normalize_phone(contact)
    else: return jsonify({'error': 'Invalid contact format'}), 400
    bookings = Booking.query.filter(
        Booking.contact == normalized, Booking.status.in_(['confirmed', 'pending_payment']),
        Booking.end_dt >= datetime.now()).order_by(Booking.start_dt).all()
    return jsonify({'bookings': [b.to_dict() for b in bookings]})

@app.route('/api/cancel/<int:booking_id>', methods=['POST'])
def api_cancel(booking_id):
    data = request.get_json() or {}
    contact = (data.get('contact') or '').strip()
    booking = Booking.query.get_or_404(booking_id)
    if is_valid_email(contact): normalized = contact.lower()
    elif is_valid_ph_phone(contact): normalized = normalize_phone(contact)
    else: return jsonify({'error': 'Invalid contact'}), 400
    if booking.contact != normalized: return jsonify({'error': 'Contact does not match'}), 403
    if booking.status == 'cancelled': return jsonify({'error': 'Already cancelled'}), 400
    if booking.start_dt < datetime.now() + timedelta(hours=1):
        return jsonify({'error': 'Cannot cancel less than 1 hour before start'}), 400
    booking.status = 'cancelled'
    db.session.commit()
    return jsonify({'success': True, 'message': 'Booking cancelled'})

# Admin
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'agayay2026')

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        if request.form.get('password') == ADMIN_PASSWORD:
            session['is_admin'] = True
            return redirect(url_for('admin_dashboard'))
        flash('Wrong password', 'error')
    return render_template_string(ADMIN_LOGIN_TPL, settings=get_settings())

@app.route('/admin/logout')
def admin_logout():
    session.pop('is_admin', None)
    return redirect(url_for('index'))

@app.route('/admin')
@admin_required
def admin_dashboard():
    settings = get_settings()
    upcoming = Booking.query.filter(
        Booking.status.in_(['confirmed', 'pending_payment']),
        Booking.start_dt >= datetime.now()).order_by(Booking.start_dt).limit(100).all()
    today = date.today()
    today_bookings = Booking.query.filter(
        Booking.status.in_(['confirmed', 'pending_payment']),
        db.func.date(Booking.start_dt) == today).order_by(Booking.start_dt).all()
    courts = Court.query.order_by(Court.id).all()
    blocks = TimeBlock.query.filter(TimeBlock.end_dt >= datetime.now()).order_by(TimeBlock.start_dt).limit(20).all()
    return render_template_string(ADMIN_TPL, upcoming=upcoming, today_bookings=today_bookings,
                                  courts=courts, blocks=blocks, settings=settings)

@app.route('/admin/settings', methods=['GET', 'POST'])
@admin_required
def admin_settings():
    settings = get_settings()
    if request.method == 'POST':
        try:
            settings.rate_under_2h = Decimal(request.form.get('rate_under_2h', '250'))
            settings.rate_2h_plus = Decimal(request.form.get('rate_2h_plus', '200'))
            settings.open_time = request.form.get('open_time', '06:00')
            settings.close_time = request.form.get('close_time', '22:00')
            settings.min_hours = float(request.form.get('min_hours', 0.5))
            settings.site_name = request.form.get('site_name', settings.site_name)
            settings.contact_email = request.form.get('contact_email', '')
            settings.contact_phone = request.form.get('contact_phone', '')
            settings.payment_note = request.form.get('payment_note', settings.payment_note)
            db.session.commit()
            flash('Settings saved', 'success')
        except Exception as e:
            flash(f'Error: {e}', 'error')
        return redirect(url_for('admin_settings'))
    return render_template_string(ADMIN_SETTINGS_TPL, settings=settings)

@app.route('/admin/courts', methods=['GET', 'POST'])
@admin_required
def admin_courts():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            name = request.form.get('name', '').strip()
            if name and not Court.query.filter_by(name=name).first():
                db.session.add(Court(name=name))
                db.session.commit()
                flash(f'Court "{name}" added', 'success')
            else:
                flash('Name empty or already exists', 'error')
        elif action == 'toggle':
            c = Court.query.get(int(request.form.get('court_id')))
            if c:
                c.is_active = not c.is_active
                db.session.commit()
                flash(f'{c.name} is now {"active" if c.is_active else "inactive"}', 'success')
        elif action == 'maintenance':
            c = Court.query.get(int(request.form.get('court_id')))
            if c:
                c.is_maintenance = not c.is_maintenance
                db.session.commit()
                flash(f'{c.name} maintenance: {"ON" if c.is_maintenance else "OFF"}', 'success')
        return redirect(url_for('admin_courts'))
    return render_template_string(ADMIN_COURTS_TPL, courts=Court.query.order_by(Court.id).all(), settings=get_settings())

@app.route('/admin/blocks', methods=['GET', 'POST'])
@admin_required
def admin_blocks():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            try:
                court_id = request.form.get('court_id')
                court_id = int(court_id) if court_id else None
                start = datetime.fromisoformat(request.form.get('start'))
                end = datetime.fromisoformat(request.form.get('end'))
                reason = request.form.get('reason', 'Maintenance').strip()
                if end <= start:
                    flash('End must be after start', 'error')
                else:
                    db.session.add(TimeBlock(court_id=court_id, start_dt=start, end_dt=end, reason=reason))
                    db.session.commit()
                    flash('Block added', 'success')
            except Exception as e:
                flash(f'Error: {e}', 'error')
        elif action == 'delete':
            bl = TimeBlock.query.get(int(request.form.get('block_id')))
            if bl:
                db.session.delete(bl)
                db.session.commit()
                flash('Block removed', 'success')
        return redirect(url_for('admin_blocks'))
    return render_template_string(ADMIN_BLOCKS_TPL,
                                  blocks=TimeBlock.query.order_by(TimeBlock.start_dt.desc()).limit(50).all(),
                                  courts=Court.query.all(), settings=get_settings())

@app.route('/admin/cancel/<int:booking_id>', methods=['POST'])
@admin_required
def admin_cancel(booking_id):
    booking = Booking.query.get_or_404(booking_id)
    booking.status = 'cancelled'
    db.session.commit()
    flash(f'Booking #{booking_id} cancelled', 'success')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/mark-paid/<int:booking_id>', methods=['POST'])
@admin_required
def admin_mark_paid(booking_id):
    booking = Booking.query.get_or_404(booking_id)
    booking.payment_status = 'paid'
    if booking.status == 'pending_payment':
        booking.status = 'confirmed'
    method = request.form.get('method')
    if method: booking.payment_method = method
    db.session.commit()
    flash(f'Booking #{booking_id} marked paid', 'success')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/export')
@admin_required
def admin_export():
    bookings = Booking.query.order_by(Booking.start_dt.desc()).limit(2000).all()
    si = io.StringIO()
    writer = csv.writer(si)
    writer.writerow(['ID', 'Court', 'Start', 'End', 'Hours', 'Rate', 'Total', 'Contact', 'Name',
                     'Status', 'Payment Status', 'Payment Method', 'Notes', 'Created'])
    for b in bookings:
        writer.writerow([b.id, b.court.name if b.court else '', b.start_dt.isoformat(), b.end_dt.isoformat(),
                         b.hours, float(b.rate_per_hour), float(b.total_price), b.contact, b.customer_name or '',
                         b.status, b.payment_status, b.payment_method or '', b.notes or '', b.created_at.isoformat()])
    output = make_response(si.getvalue())
    output.headers['Content-Disposition'] = f'attachment; filename=bookings_{date.today()}.csv'
    output.headers['Content-type'] = 'text/csv'
    return output

# ═══════════════════════════════════════════════════════════════
# INIT & RUN
# ═══════════════════════════════════════════════════════════════
def init_db():
    with app.app_context():
        db.create_all()
        if Court.query.count() == 0:
            db.session.add(Court(name='Court 1'))
            db.session.add(Court(name='Court 2'))
            db.session.commit()
            print('Created 2 courts')
        if Settings.query.count() == 0:
            db.session.add(Settings())
            db.session.commit()
            print('Created default settings')

if __name__ == '__main__':
    init_db()
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=os.environ.get('FLASK_DEBUG', '0') == '1')
