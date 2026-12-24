-- home_media.lua: the buttons Home Media shows over the video (v0.5.0).
--
-- mpv loads it at start (mpv.py, --script). The backend decides when to show
-- something (app/play_next.py) and this draws it, takes the keys and mouse
-- clicks, counts down and answers. Both ways over mpv's IPC pipe:
--   in:   script-message hm-offer <json>    buttons that stay until answered:
--                          {id, caption, next, dismiss, seconds, busy}
--         script-message hm-clear           take them away
--         script-message hm-button <json>   one button that shows only while
--                          the mouse moves: {id, caption, next, busy}
--         script-message hm-button-off      no longer
--   out:  script-message hm-choice <id> next|dismiss key|mouse|countdown
-- seconds: count down on the first button and choose it at 0 (stands still
--   while paused). Without it the buttons wait.
-- An offer covers the mouse button; once answered "dismiss" or cleared, the
-- mouse button works again, until the file ends or hm-button-off.
--
-- Left clicks are taken only while the pointer is on a button: mpv's own seek
-- bar shows on the same mouse movement and needs them.
--
-- An overlay, not a window: it works in exclusive fullscreen and with either
-- renderer (tested on both PCs, 2026-12-23).
local utils = require "mp.utils"

local H = 1080 -- the overlay's height in its own units, whatever the screen is
local BUTTON_H, GAP, MARGIN = 84, 24, 80
local on_click -- set below
local overlay = mp.create_osd_overlay("ass-events")
-- offer: what's on screen now. quiet: the button that waits for the mouse.
local offer, quiet, buttons, selected, left, message = nil, nil, {}, 1, nil, nil
local ticker, hider, bound, clicks = nil, nil, {}, false

-- The mouse button goes this long after the last movement (mpv hides the
-- pointer after 1 s too), or a bit later with the pointer on it.
local HIDE_S, HIDE_HOVER_S = 1, 3
-- Less than this isn't movement: a mouse on a sofa arm trembles.
local MOVED = 6
local last_x, last_y = nil, nil

local function width()
    local d = mp.get_property_native("osd-dimensions")
    if not d or d.h == 0 then return 1920 end
    return H * d.w / d.h
end

local function escape(s)
    return (tostring(s):gsub("\\", "\\\\"):gsub("{", "\\{"):gsub("\n", " "))
end

-- Wide enough for the text (no way to measure it here).
local function button_width(s) return 90 + 23 * #s end

local function label(b)
    if b.id == "next" and left then return b.text .. "  " .. left end
    return b.text
end

local function layout()
    local x = width() - MARGIN
    for i = #buttons, 1, -1 do
        local b = buttons[i]
        -- Room for the countdown from the start, so the button doesn't resize.
        b.w = button_width(b.text .. (b.id == "next" and offer.seconds and "  10" or ""))
        b.y = H - 200
        b.x = x - b.w
        x = b.x - GAP
    end
end

local function rect(x, y, w, h, colour, alpha)
    return string.format(
        "{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H%s&\\1a&H%s&\\p1}m %d %d l %d %d %d %d %d %d{\\p0}",
        colour, alpha, x, y, x + w, y, x + w, y + h, x, y + h)
end

local function text(align, x, y, size, colour, s)
    return string.format("{\\an%d\\pos(%d,%d)\\fs%d\\bord2\\3c&H101010&\\shad0\\1c&H%s&\\b1}%s",
        align, x, y, size, colour, escape(s))
end

local function draw()
    if not offer then overlay:remove(); return end
    local out = {}
    layout()
    local right = width() - MARGIN
    if message then
        out[1] = text(3, right, H - 130, 42, "FFFFFF", message)
    else
        if offer.caption then
            out[1] = text(3, right, H - 200 - 18, 40, "FFFFFF", offer.caption)
        end
        for i, b in ipairs(buttons) do
            local on = i == selected
            out[#out + 1] = rect(b.x, b.y, b.w, BUTTON_H, on and "FFFFFF" or "202020", on and "00" or "30")
            out[#out + 1] = string.format(
                "{\\an5\\pos(%d,%d)\\fs42\\bord0\\shad0\\1c&H%s&\\b1}%s",
                b.x + b.w / 2, b.y + BUTTON_H / 2, on and "101010" or "FFFFFF", escape(label(b)))
        end
    end
    overlay.res_x, overlay.res_y = math.floor(width()), H
    overlay.data = table.concat(out, "\n")
    overlay:update()
end

local function take_clicks(on)
    if on == clicks then return end
    clicks = on
    if on then
        mp.add_forced_key_binding("MBTN_LEFT", "hm-click", on_click)
        -- mpv's double click leaves fullscreen.
        mp.add_forced_key_binding("MBTN_LEFT_DBL", "hm-click2", function() end)
    else
        mp.remove_key_binding("hm-click")
        mp.remove_key_binding("hm-click2")
    end
end

local function release()
    take_clicks(false)
    if ticker then ticker:kill(); ticker = nil end
    if hider then hider:kill(); hider = nil end
    for _, k in ipairs(bound) do mp.remove_key_binding("hm-" .. k) end
    bound = {}
end

local function clear()
    release()
    offer, message, left = nil, nil, nil
    draw()
end

local function choose(id, how)
    if not offer or message then return end
    release()
    mp.commandv("script-message", "hm-choice", tostring(offer.id), id, how)
    if id == "next" and offer.busy then
        message = offer.busy -- stays until the next file starts
        draw()
    else
        clear()
    end
end

local function hit()
    local m, d = mp.get_property_native("mouse-pos"), mp.get_property_native("osd-dimensions")
    if not m or not d or d.h == 0 then return nil end
    local x, y = m.x * H / d.h, m.y * H / d.h
    for i, b in ipairs(buttons) do
        if b.x and x >= b.x and x <= b.x + b.w and y >= b.y and y <= b.y + BUTTON_H then return i end
    end
end

local function bind(key, fn)
    mp.add_forced_key_binding(key, "hm-" .. key, fn)
    bound[#bound + 1] = key
end

local function show(o)
    release()
    offer, message, selected = o, nil, 1
    left = o.seconds
    buttons = { { id = "next", text = o.next } }
    if o.dismiss then buttons[2] = { id = "dismiss", text = o.dismiss } end
    local function enter() choose(buttons[selected].id, "key") end
    bind("ENTER", enter)
    bind("KP_ENTER", enter)
    if o.dismiss then
        bind("LEFT", function() selected = 1; draw() end)
        bind("RIGHT", function() selected = 2; draw() end)
        bind("ESC", function() choose("dismiss", "key") end)
    end
    draw()
    take_clicks(hit() ~= nil)
    if left then
        ticker = mp.add_periodic_timer(1, function()
            if mp.get_property_bool("pause") then return end
            left = left - 1
            if left <= 0 then choose("next", "countdown") else draw() end
        end)
    end
end

on_click = function()
    local i = hit()
    if i then choose(buttons[i].id, "mouse") end
end

-- The mouse moved (or is still on the button): show it, and hide it soon.
local function show_quiet()
    if offer ~= quiet then show(quiet) end
    if hider then hider:kill() end
    hider = mp.add_timeout(hit() and HIDE_HOVER_S or HIDE_S, clear)
end

mp.register_script_message("hm-offer", function(json)
    local o = utils.parse_json(json or "")
    if type(o) == "table" and o.id and o.next then show(o) end
end)
mp.register_script_message("hm-clear", function()
    if offer ~= quiet then clear() end
end)
mp.register_script_message("hm-button", function(json)
    local o = utils.parse_json(json or "")
    if type(o) ~= "table" or not o.id or not o.next then return end
    if offer and offer == quiet then clear() end
    quiet = o
end)
mp.register_script_message("hm-button-off", function()
    if offer and offer == quiet then clear() end
    quiet = nil
end)

mp.observe_property("mouse-pos", "native", function(_, m)
    if not m then return end
    if m.hover == false then -- on another screen
        if offer and offer == quiet and not message then clear() end
        take_clicks(false)
        return
    end
    local d = mp.get_property_native("osd-dimensions")
    local unit = d and d.h > 0 and d.h / H or 1
    local moved = last_x == nil
        or math.max(math.abs(m.x - last_x), math.abs(m.y - last_y)) >= MOVED * unit
    -- The first position mpv reports is where the pointer was, not a move.
    local first = last_x == nil
    if moved then last_x, last_y = m.x, m.y end
    if message then return end
    if moved and not first and quiet and (offer == nil or offer == quiet) then show_quiet() end
    if offer then
        local i = hit()
        take_clicks(i ~= nil)
        if i and i ~= selected then selected = i; draw() end
    end
end)
mp.observe_property("osd-dimensions", "native", function() if offer then draw() end end)
-- Another file (the next episode, or anything else) starts clean.
mp.register_event("start-file", function() quiet = nil; clear() end)
