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
--         script-message hm-skip <json>     this file's recap and intro, once
--                          their times are known: a list of
--                          {from, to, text, show}, in seconds
--   out:  script-message hm-choice <id> next|dismiss key|mouse|countdown
--         script-message hm-skipped key|mouse <text>
--         script-message hm-ended <position>   just before a file is closed:
--                          mpv says "eof" for a lost connection too, and the
--                          backend's own last look can be 2 s old
-- seconds: count down on the first button and choose it at 0 (stands still
--   while paused). Without it the buttons wait.
-- An offer covers the mouse button; once answered "dismiss" or cleared, the
-- mouse button works again, until the file ends or hm-button-off.
--
-- Skip intro (and Skip recap) shows by itself for the first "show" seconds of
-- the intro, and on mouse movement until it ends. It jumps to the end right here, without the
-- backend. It shares the mouse button's place: an intro is over long before
-- the next episode comes up.
--
-- The close button, top right, needs no message: it shows on any mouse
-- movement while something plays, and quits mpv like its q key does. The
-- backend saves the position when mpv is gone (playback.py).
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
-- What is drawn: offer and the rest as they are now, or as they were while
-- they fade out. fade: set below. leaving: on its way out for want of mouse
-- movement; takes clicks and keys until it's gone.
local view, fade, leaving = nil, nil, false
-- skips: the parts that can be skipped (recap, intro), each with its button.
-- skip: the one playing now, or nil. skip_until: shown without the mouse until
-- then (mp.get_time).
local skips, skip, skip_until, skip_timer = {}, nil, 0, nil
-- The close button: its size and distance to the edges.
local CLOSE, CLOSE_MARGIN = 60, 40
local close_overlay = mp.create_osd_overlay("ass-events")
local close_fade, close_hider = nil, nil -- close_fade: set below
-- A fade in or out takes this long. An overlay can't animate by itself, so it
-- is drawn again at each step.
local FADE_S, FADE_STEP_S = 0.5, 1 / 30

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

-- Fades something in and out. draw() draws it at fade.level: 0 is gone, 1 is
-- fully there. Turning around halfway carries on from where it is.
local function new_fade(draw)
    local fade, goal, timer, last = { level = 0 }, 0, nil, 0
    local function stop()
        if timer then timer:kill(); timer = nil end
    end
    local function step()
        local now = mp.get_time()
        local change = (now - last) / FADE_S
        last = now
        if goal > fade.level then fade.level = math.min(goal, fade.level + change)
        else fade.level = math.max(goal, fade.level - change) end
        if fade.level == goal then stop() end
        draw()
    end
    function fade.to(level)
        goal = level
        if timer or fade.level == goal then return end
        last = mp.get_time()
        timer = mp.add_periodic_timer(FADE_STEP_S, step)
    end
    -- On its way in, or still to be seen: takes clicks.
    function fade.live() return goal > 0 or fade.level > 0 end
    function fade.off() -- at once
        stop()
        goal, fade.level = 0, 0
        draw()
    end
    return fade
end

-- An ASS alpha ("00" is solid, "FF" is clear) at a fade's level.
local function faded(alpha, level)
    return string.format("%02X", math.floor(255 - (255 - tonumber(alpha, 16)) * level + 0.5))
end

local function text(align, x, y, size, colour, s, level)
    return string.format(
        "{\\an%d\\pos(%d,%d)\\fs%d\\bord2\\3c&H101010&\\shad0\\1c&H%s&\\1a&H%s&\\3a&H%s&\\b1}%s",
        align, x, y, size, colour, faded("00", level), faded("00", level), escape(s))
end

local function paint()
    local level = fade.level
    if level == 0 or not view then
        overlay:remove()
        if not fade.live() then view = nil end -- gone, rather than about to come
        return
    end
    local out = {}
    local right = width() - MARGIN
    if view.message then
        out[1] = text(3, right, H - 130, 42, "FFFFFF", view.message, level)
    else
        if view.caption then
            out[1] = text(3, right, H - 200 - 18, 40, "FFFFFF", view.caption, level)
        end
        for i, b in ipairs(view.buttons) do
            local on = i == view.selected
            out[#out + 1] = rect(b.x, b.y, b.w, BUTTON_H, on and "FFFFFF" or "202020",
                faded(on and "00" or "30", level))
            out[#out + 1] = string.format(
                "{\\an5\\pos(%d,%d)\\fs42\\bord0\\shad0\\1c&H%s&\\1a&H%s&\\b1}%s",
                b.x + b.w / 2, b.y + BUTTON_H / 2, on and "101010" or "FFFFFF", faded("00", level),
                escape(b.label))
        end
    end
    overlay.res_x, overlay.res_y = math.floor(width()), H
    overlay.data = table.concat(out, "\n")
    overlay:update()
end

-- After any change of what's offered: fades in what is new, and out what went.
local function draw()
    if not offer then
        fade.to(0)
        return
    end
    layout()
    view = { caption = offer.caption, message = message, selected = selected, buttons = {} }
    for i, b in ipairs(buttons) do
        view.buttons[i] = { x = b.x, y = b.y, w = b.w, label = label(b) }
    end
    if not leaving then fade.to(1) end
    paint()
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

local function pointer()
    local m, d = mp.get_property_native("mouse-pos"), mp.get_property_native("osd-dimensions")
    if not m or not d or d.h == 0 or m.hover == false then return nil end
    return m.x * H / d.h, m.y * H / d.h
end

-- Which offered button the pointer is on.
local function hit()
    local x, y = pointer()
    if not x or not offer or message then return nil end
    for i, b in ipairs(buttons) do
        if b.x and x >= b.x and x <= b.x + b.w and y >= b.y and y <= b.y + BUTTON_H then return i end
    end
end

-- On the close button, or between it and the corner: easy to hit by pushing
-- the mouse into it.
local function on_close()
    local x, y = pointer()
    local reach = CLOSE_MARGIN + CLOSE
    return close_fade.live() and x ~= nil and x >= width() - reach and y <= reach
end

-- After anything that shows, hides or moves a button, or the pointer.
local function aim() take_clicks(on_close() or hit() ~= nil) end

local function draw_close()
    local level = close_fade.level
    if level == 0 then close_overlay:remove(); return end
    local on = on_close()
    local x, y = width() - CLOSE_MARGIN - CLOSE, CLOSE_MARGIN
    local cx, cy, out = x + CLOSE / 2, y + CLOSE / 2, {}
    out[1] = rect(x, y, CLOSE, CLOSE, on and "FFFFFF" or "202020", faded(on and "00" or "30", level))
    -- The X is one shape: a font's could be missing or off centre, and two
    -- bars would show where they cross while it fades. l: half its width,
    -- t: half its thickness.
    local l, t = 14, 2.5
    local points = { 0, -2 * t, l - t, -l - t, l + t, -l + t, 2 * t, 0, l + t, l - t, l - t, l + t,
                     0, 2 * t, -l + t, l + t, -l - t, l - t, -2 * t, 0, -l - t, -l + t, -l + t, -l - t }
    local path = {}
    for i = 1, #points, 2 do
        path[#path + 1] = string.format("%.1f %.1f", cx + points[i], cy + points[i + 1])
    end
    out[2] = string.format("{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H%s&\\1a&H%s&\\p1}m %s l %s{\\p0}",
        on and "101010" or "FFFFFF", faded("00", level), path[1], table.concat(path, " ", 2))
    close_overlay.res_x, close_overlay.res_y = math.floor(width()), H
    close_overlay.data = table.concat(out, "\n")
    close_overlay:update()
end

close_fade = new_fade(function() draw_close(); aim() end)

local function hide_close()
    if close_hider then close_hider:kill(); close_hider = nil end
    close_fade.to(0)
end

-- The mouse moved: show it, or keep it, and hide it soon.
local function show_close()
    close_fade.to(1)
    if close_hider then close_hider:kill() end
    close_hider = mp.add_timeout(on_close() and HIDE_HOVER_S or HIDE_S, hide_close)
end

local function release()
    leaving = false
    if ticker then ticker:kill(); ticker = nil end
    if hider then hider:kill(); hider = nil end
    for _, k in ipairs(bound) do mp.remove_key_binding("hm-" .. k) end
    bound = {}
end

local function clear()
    release()
    offer, message, left = nil, nil, nil
    draw()
    aim()
end

local function choose(id, how)
    if not offer or message then return end
    release()
    if offer == skip then
        mp.commandv("seek", tostring(skip.to), "absolute+exact")
        mp.commandv("script-message", "hm-skipped", how, skip.next)
        quiet = nil -- skip stays until the position has moved on
        clear()
        return
    end
    mp.commandv("script-message", "hm-choice", tostring(offer.id), id, how)
    if id == "next" and offer.busy then
        message = offer.busy -- stays until the next file starts
        draw()
        aim()
    else
        clear()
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
    aim()
    if left then
        ticker = mp.add_periodic_timer(1, function()
            if mp.get_property_bool("pause") then return end
            left = left - 1
            if left <= 0 then choose("next", "countdown") else draw() end
        end)
    end
end

on_click = function()
    if on_close() then mp.command("quit"); return end
    local i = hit()
    if i then choose(buttons[i].id, "mouse") end
end

fade = new_fade(function()
    if leaving and fade.level == 0 then clear() end
    paint()
end)

-- The mouse moved (or is still on the button): show it, and hide it soon.
local function show_quiet()
    if offer ~= quiet then show(quiet) end
    if hider then hider:kill() end
    if leaving then leaving = false; fade.to(1) end
    local wait = hit() and HIDE_HOVER_S or HIDE_S
    if quiet == skip then wait = math.max(wait, skip_until - mp.get_time()) end
    hider = mp.add_timeout(wait, function() leaving = true; fade.to(0) end)
end

local function check_skip()
    local t = mp.get_property_number("time-pos")
    local now = nil
    for _, part in ipairs(skips) do
        -- Not in its last second: nothing left to skip.
        if t ~= nil and t >= part.from and t < part.to - 1 then now = part end
    end
    if now == skip then return end
    if skip and quiet == skip then
        if offer == skip then clear() end
        quiet = nil
    end
    skip = now
    if skip then
        if offer and offer == quiet and not message then clear() end
        quiet = skip
        skip_until = mp.get_time() + skip.show
        if not offer then show_quiet() end
    end
end

local function forget_skip()
    if skip_timer then skip_timer:kill(); skip_timer = nil end
    if skip and quiet == skip then
        if offer == skip then clear() end
        quiet = nil
    end
    skips, skip = {}, nil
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
    if skip and quiet == skip then return end -- that one isn't play next's
    if offer and offer == quiet then clear() end
    quiet = nil
end)
mp.register_script_message("hm-skip", function(json)
    local parts = utils.parse_json(json or "")
    if type(parts) ~= "table" then return end
    forget_skip()
    for _, o in ipairs(parts) do
        if type(o) == "table" and tonumber(o.from) and tonumber(o.to) and o.text then
            skips[#skips + 1] = { id = "skip", next = o.text, from = o.from, to = o.to,
                show = tonumber(o.show) or 0 }
        end
    end
    if #skips == 0 then return end
    skip_timer = mp.add_periodic_timer(0.25, check_skip)
    check_skip()
end)

mp.observe_property("mouse-pos", "native", function(_, m)
    if not m then return end
    if m.hover == false then -- on another screen
        if offer and offer == quiet and not message
            and not (quiet == skip and mp.get_time() < skip_until) then clear() end
        hide_close()
        return
    end
    local d = mp.get_property_native("osd-dimensions")
    local unit = d and d.h > 0 and d.h / H or 1
    local moved = last_x == nil
        or math.max(math.abs(m.x - last_x), math.abs(m.y - last_y)) >= MOVED * unit
    -- The first position mpv reports is where the pointer was, not a move.
    local first = last_x == nil
    if moved then last_x, last_y = m.x, m.y end
    if moved and not first then
        show_close()
        if quiet and not message and (offer == nil or offer == quiet) then show_quiet() end
    end
    local i = hit()
    if i and i ~= selected then selected = i; draw() end
    if close_fade.level > 0 then draw_close() end
    aim()
end)
mp.observe_property("osd-dimensions", "native", function()
    if offer then draw() else fade.off() end
    if close_fade.level > 0 then draw_close() end
end)
mp.add_hook("on_unload", 50, function()
    local t = mp.get_property_number("time-pos")
    if t then mp.commandv("script-message", "hm-ended", tostring(t)) end
end)
-- Another file (the next episode, or anything else) starts clean.
mp.register_event("start-file", function() quiet = nil; forget_skip(); clear(); fade.off(); hide_close(); close_fade.off() end)
