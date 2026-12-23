"""Builds the td_tool_light component. Run inside TouchDesigner with `folder` set to this src folder."""
import os


def build(folder, name='td_tool_light', port=18770):
    def text(file):
        with open(os.path.join(folder, file), encoding='utf-8') as f:
            return f.read()

    old = root.op(name)
    x, y = (old.nodeX, old.nodeY) if old else (900, -600)
    if old:
        old.destroy()
    comp = root.create(baseCOMP, name)
    comp.nodeX, comp.nodeY = x, y
    comp.color = (0.85, 0.42, 0.12)

    page = comp.appendCustomPage('Connection')

    def add(method, par_name, label, help_text, value=None, read_only=False):
        par = getattr(page, method)(par_name, label=label)[0]
        par.help = help_text
        if value is not None:
            par.default = value
            par.val = value
        par.readOnly = read_only
        return par

    add('appendToggle', 'Active', 'Active', 'Start or stop the MCP server.', False)
    add('appendStr', 'Status', 'Status', 'Addresses where the server is listening.', 'Off', True)
    port_par = add('appendInt', 'Port', 'Port', 'Port of the server. Two open projects need different ports.', port)
    port_par.min, port_par.max, port_par.clampMin, port_par.clampMax = 1024, 65535, True, True
    port_par.normMin, port_par.normMax = 18700, 18800
    add('appendToggle', 'Remote', 'Tailscale',
        'Accept computers of your Tailscale network that have the same password.', True)
    add('appendToggle', 'Localnetwork', 'Local Network',
        'Also accept computers with the same password on the same wifi or cable, without Tailscale. Turn it on only in networks you trust '
        'or where there is no internet: the local network does not encrypt what is sent.', False)
    add('appendStr', 'Password', 'Password',
        'Type the same password on all your computers and press Enter: they can then work on each other. Use 6 words that have '
        'nothing to do with each other. Capitals, accents and spaces make no difference. The field empties itself because the '
        'password is not kept in the project. Write it on paper: it cannot be read back from here.', '').startSection = True
    add('appendStr', 'Passwordstatus', 'Password Status', 'Whether this computer has a password.', 'Not set', True)
    add('appendStr', 'Servername', 'Server Name', 'Name that Claude gives to this server.', 'td_light').startSection = True
    add('appendPulse', 'Copylocal', 'Copy Local Command',
        'Copy the command that connects Claude Code on this computer. It gives access to this computer: do not share it.')
    add('appendPulse', 'Copyremote', 'Copy Remote Command',
        'Copy the command that connects Claude Code on a computer without TouchDesigner to this one only. It gives access to this computer: '
        'share it only with whoever should enter.')

    add('appendToggle', 'Livetext', 'Live Text',
        'Show the code that Claude runs on the picture of this component. It is never saved in the project.', True).startSection = True

    for i, node in enumerate(('text_tool_ext', 'text_server', 'text_peers', 'text_screen')):
        dat = comp.create(textDAT, node)
        dat.text, dat.par.language = text(node + '.py'), 'python'
        dat.nodeX, dat.nodeY = i * 200, 0
    parexec = comp.create(parameterexecuteDAT, 'parexec_controls')
    parexec.nodeX, parexec.nodeY = 800, 0
    parexec.par.op, parexec.par.pars = '..', '*'
    parexec.par.custom, parexec.par.builtin, parexec.par.valuechange, parexec.par.onpulse = True, False, True, True
    parexec.text = ('def onValueChange(par, prev):\n\tparent().ext.LightToolExt.OnValue(par.name)\n\n'
                    'def onPulse(par):\n\tparent().ext.LightToolExt.OnPulse(par.name)\n')
    execute = comp.create(executeDAT, 'execute_start')
    execute.nodeX, execute.nodeY = 1000, 0
    execute.par.start = True
    # Touching the extension on start makes sure it is running when a project opens.
    execute.text = 'def onStart():\n\tparent().ext.LightToolExt\n'
    viewer = comp.create(opviewerTOP, 'opviewer_capture')
    viewer.nodeX, viewer.nodeY = 1200, 0
    viewer.par.outputresolution, viewer.par.resolutionw, viewer.par.resolutionh = 'custom', 1280, 720

    # Picture of the component. Nothing here cooks unless the server state or the live text changes.
    # The images are locked TOPs: a Movie File In would cook on every frame, even for a still.
    pictures = {}
    for node, file, y in (('script_robot_on', 'image_on.jpg', -200), ('script_robot_off', 'image_off.jpg', -400)):
        picture = pictures[node] = comp.create(scriptTOP, node)
        for docked in list(picture.docked):
            docked.destroy()
        picture.par.callbacks = ''
        picture.lock = True  # Only a locked Script TOP accepts pixels from outside.
        with open(os.path.join(folder, file), 'rb') as f:
            picture.loadByteArray('.jpg', f.read())
        picture.nodeX, picture.nodeY = 0, y
    dim = comp.create(levelTOP, 'level_dim')
    dim.par.brightness1.expr = '0.4 if parent().ext.LightToolExt.Dimmed else 1'
    dim.nodeX, dim.nodeY = 200, -200
    switch = comp.create(switchTOP, 'switch_running')
    switch.par.index.expr = "parent().par.Status.eval().startswith('On')"
    switch.nodeX, switch.nodeY = 400, -300
    image = comp.create(nullTOP, 'null_image')
    image.nodeX, image.nodeY = 600, -300
    dim.inputConnectors[0].connect(pictures['script_robot_on'])
    switch.inputConnectors[0].connect(pictures['script_robot_off'])
    switch.inputConnectors[1].connect(dim)
    image.inputConnectors[0].connect(switch)

    # The text is a panel on top of the image: Text COMPs understand colour codes, Text TOPs do not.
    screen = comp.create(containerCOMP, 'container_screen')
    screen.nodeX, screen.nodeY = 800, -300
    screen.par.w, screen.par.h, screen.par.top = 1024, 1024, 'null_image'
    live = screen.create(textCOMP, 'text_live')
    for docked in list(live.docked):
        docked.destroy()
    live.par.callbacks = ''
    live.par.w, live.par.h, live.par.bgalpha = 1024, 1024, 0
    live.par.text.expr = "parent(2).ext.LightToolExt.ScreenText if parent(2).par.Status.eval().startswith('On') else ''"
    live.par.type, live.par.formatcodes, live.par.wordwrap, live.par.editmode = 'multiline', True, False, 'locked'
    live.par.font, live.par.fontsizeunits, live.par.fontsize = 'Consolas', 'pixels', 40
    live.par.alignx, live.par.aligny, live.par.textoffsetx, live.par.textoffsety = 'left', 'bottom', 28, 20
    comp.par.opviewer = './container_screen'
    comp.viewer = True

    note = comp.create(annotateCOMP, 'annotate_info')
    note.name = 'annotate_info'  # Annotates ignore the name given to create()
    note.nodeX, note.nodeY, note.nodeWidth, note.nodeHeight = -40, -460, 1440, 720
    note.par.Titletext = 'td_tool_light'
    note.par.Bodytext = ('MCP server: td_code runs Python, capture returns images, computers lists the others you can work on. '
                         'All your computers use the same password, which is never saved in the project.')

    comp.par.ext0object = "op('./text_tool_ext').module.LightToolExt(me)"
    comp.par.ext0promote = False
    comp.par.initextonstart = True
    comp.initializeExtensions()
    return comp
