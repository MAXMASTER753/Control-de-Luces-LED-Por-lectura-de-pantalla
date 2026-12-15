import javax.imageio.ImageIO;
import javax.swing.BorderFactory;
import javax.swing.JButton;
import javax.swing.JFrame;
import javax.swing.ImageIcon;
import javax.swing.JLabel;
import javax.swing.JOptionPane;
import javax.swing.JPanel;
import javax.swing.JSlider;
import javax.swing.JTextField;
import javax.swing.JComboBox;
import javax.swing.SwingConstants;
import javax.swing.SwingUtilities;
import javax.swing.border.EmptyBorder;
import javax.swing.event.ChangeEvent;
import java.awt.BorderLayout;
import java.awt.BasicStroke;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.Graphics;
import java.awt.Graphics2D;
import java.awt.GridLayout;
import java.awt.Image;
import java.awt.Insets;
import java.awt.Point;
import java.awt.Rectangle;
import java.awt.RenderingHints;
import java.awt.Toolkit;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Hashtable;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

public final class LuzAmbientalApp {
    private static final Color BACKGROUND = new Color(23, 25, 30);
    private static final Color CARD = new Color(36, 39, 46);
    private static final Color TEXT = new Color(244, 244, 245);
    private static final Color MUTED = new Color(161, 161, 170);
    private static final Color ACCENT = new Color(69, 214, 160);
    private static final Color BORDER = new Color(54, 58, 67);

    private final JFrame frame = new JFrame("Luz ambiental");
    private final JLabel status = new JLabel("Iniciando controlador Bluetooth...");
    private final JPanel colorSwatch = new JPanel();
    private final JTextField hexField = new JTextField("#3866E8", 9);
    private final JSlider intensity = new JSlider(100, 1000, 500);
    private final JComboBox<MonitorOption> monitorSelector = new JComboBox<>();
    private final JLabel monitorPreview = new JLabel("Selecciona una pantalla para verla.", SwingConstants.CENTER);
    private final List<JButton> interfaceButtons = new ArrayList<>();
    private final JButton connectButton = actionButton("Conectar bombillo", true);
    private final JButton disconnectButton = actionButton("Desconectar", false);
    private final JButton listenStripButton = actionButton("Escuchar TuyaAPP (20 s)", true);
    private final JButton startButton = actionButton("Iniciar lectura", true);
    private final JButton stopButton = actionButton("Detener", false);
    private final JButton applyButton = actionButton("Aplicar color", true);
    private final ColorPicker colorPicker = new ColorPicker(this::pickerChanged);
    private volatile Process backend;
    private BufferedWriter backendInput;
    private volatile boolean backendReady;
    private volatile boolean connected;
    private volatile boolean reading;
    private volatile boolean connecting;
    private volatile boolean listeningStrip;
    private volatile boolean stopping;
    private volatile boolean closing;
    private volatile boolean monitorsLoaded;
    private JButton maximizeButton;
    private JButton fullScreenButton;
    private Rectangle normalBounds;
    private boolean maximized;
    private boolean fullScreen;
    private Color previewColor = new Color(56, 102, 232);

    public static void main(String[] args) {
        SwingUtilities.invokeLater(LuzAmbientalApp::new);
    }

    private LuzAmbientalApp() {
        buildWindow();
        startBackend();
    }

    private void buildWindow() {
        colorPicker.setColor(previewColor);
        frame.setUndecorated(true);
        frame.setDefaultCloseOperation(JFrame.DO_NOTHING_ON_CLOSE);
        frame.setMinimumSize(new Dimension(760, 760));
        frame.setSize(920, 800);
        frame.setLocationRelativeTo(null);

        JPanel root = new JPanel(new BorderLayout());
        root.setBackground(BACKGROUND);
        root.add(createWindowBar(), BorderLayout.NORTH);

        JPanel content = new JPanel(new BorderLayout(14, 14));
        content.setBackground(BACKGROUND);
        content.setBorder(new EmptyBorder(16, 22, 20, 22));
        JPanel header = new JPanel(new GridLayout(1, 1));
        header.setBackground(BACKGROUND);
        JLabel subtitle = new JLabel("Sincroniza el bombillo o elige un color a tu gusto.");
        subtitle.setFont(new Font("Segoe UI", Font.PLAIN, 12));
        subtitle.setForeground(MUTED);
        header.add(subtitle);
        content.add(header, BorderLayout.NORTH);

        JPanel screenPanel = createScreenPanel();
        JPanel manualPanel = createManualPanel();
        content.add(new ResponsiveWorkspace(screenPanel, manualPanel), BorderLayout.CENTER);
        root.add(content, BorderLayout.CENTER);

        frame.setContentPane(root);
        frame.addWindowListener(new java.awt.event.WindowAdapter() {
            @Override
            public void windowClosing(java.awt.event.WindowEvent event) {
                closeBackend();
            }
        });
        frame.setVisible(true);
    }

    private JPanel createWindowBar() {
        JPanel windowBar = new JPanel(new BorderLayout());
        windowBar.setBackground(CARD);
        windowBar.setBorder(BorderFactory.createMatteBorder(0, 0, 1, 0, BORDER));
        windowBar.setPreferredSize(new Dimension(0, 40));

        JLabel title = new JLabel("Luz ambiental");
        title.setFont(new Font("Segoe UI", Font.BOLD, 14));
        title.setForeground(TEXT);
        title.setBorder(new EmptyBorder(0, 16, 0, 0));
        windowBar.add(title, BorderLayout.CENTER);

        JPanel controls = new JPanel(new GridLayout(1, 4));
        controls.setOpaque(false);
        JButton minimizeButton = windowControlButton("minimize", "Minimizar", false);
        maximizeButton = windowControlButton("maximize", "Maximizar", false);
        fullScreenButton = windowControlButton("fullscreen", "Pantalla completa", false);
        JButton closeButton = windowControlButton("close", "Cerrar", true);
        minimizeButton.addActionListener(event -> frame.setState(JFrame.ICONIFIED));
        maximizeButton.addActionListener(event -> toggleMaximized());
        fullScreenButton.addActionListener(event -> toggleFullScreen());
        closeButton.addActionListener(event -> closeBackend());
        controls.add(minimizeButton);
        controls.add(maximizeButton);
        controls.add(fullScreenButton);
        controls.add(closeButton);
        windowBar.add(controls, BorderLayout.EAST);

        MouseAdapter dragWindow = new MouseAdapter() {
            private Point dragOffset;

            @Override
            public void mousePressed(MouseEvent event) {
                if (event.getClickCount() == 2) {
                    toggleMaximized();
                } else if (!maximized && !fullScreen) {
                    dragOffset = event.getLocationOnScreen();
                    dragOffset.translate(-frame.getX(), -frame.getY());
                }
            }

            @Override
            public void mouseDragged(MouseEvent event) {
                if (dragOffset != null && !maximized && !fullScreen) {
                    Point location = event.getLocationOnScreen();
                    frame.setLocation(location.x - dragOffset.x, location.y - dragOffset.y);
                }
            }

            @Override
            public void mouseReleased(MouseEvent event) {
                dragOffset = null;
            }
        };
        windowBar.addMouseListener(dragWindow);
        windowBar.addMouseMotionListener(dragWindow);
        title.addMouseListener(dragWindow);
        title.addMouseMotionListener(dragWindow);
        return windowBar;
    }

    private JButton windowControlButton(String iconName, String tooltip, boolean closeButton) {
        JButton button = new JButton(new WindowControlIcon(iconName));
        button.setToolTipText(tooltip);
        button.setForeground(TEXT);
        button.setBackground(CARD);
        button.setBorderPainted(false);
        button.setFocusPainted(false);
        button.setContentAreaFilled(false);
        button.setOpaque(true);
        button.setPreferredSize(new Dimension(46, 39));
        button.addMouseListener(new MouseAdapter() {
            @Override
            public void mouseEntered(MouseEvent event) {
                button.setBackground(closeButton ? new Color(196, 54, 60) : new Color(54, 58, 67));
            }

            @Override
            public void mouseExited(MouseEvent event) {
                button.setBackground(CARD);
            }
        });
        return button;
    }

    private void toggleMaximized() {
        if (fullScreen) {
            return;
        }
        if (maximized) {
            maximized = false;
            frame.setBounds(normalBounds);
        } else {
            normalBounds = frame.getBounds();
            maximized = true;
            frame.setBounds(workAreaBounds());
        }
        updateMaximizeButton();
    }

    private void toggleFullScreen() {
        if (fullScreen) {
            fullScreen = false;
            frame.setBounds(maximized ? workAreaBounds() : normalBounds);
            fullScreenButton.setIcon(new WindowControlIcon("fullscreen"));
            fullScreenButton.setToolTipText("Pantalla completa");
        } else {
            if (!maximized) {
                normalBounds = frame.getBounds();
            }
            fullScreen = true;
            frame.setBounds(frame.getGraphicsConfiguration().getBounds());
            fullScreenButton.setIcon(new WindowControlIcon("fullscreen-exit"));
            fullScreenButton.setToolTipText("Salir de pantalla completa");
        }
        frame.revalidate();
        frame.repaint();
    }

    private Rectangle workAreaBounds() {
        java.awt.GraphicsConfiguration configuration = frame.getGraphicsConfiguration();
        Rectangle bounds = new Rectangle(configuration.getBounds());
        Insets insets = Toolkit.getDefaultToolkit().getScreenInsets(configuration);
        bounds.x += insets.left;
        bounds.y += insets.top;
        bounds.width -= insets.left + insets.right;
        bounds.height -= insets.top + insets.bottom;
        return bounds;
    }

    private void updateMaximizeButton() {
        if (maximizeButton != null) {
            maximizeButton.setIcon(new WindowControlIcon(maximized ? "restore" : "maximize"));
            maximizeButton.setToolTipText(maximized ? "Restaurar" : "Maximizar");
        }
    }

    private static final class WindowControlIcon implements javax.swing.Icon {
        private final String name;

        private WindowControlIcon(String name) {
            this.name = name;
        }

        @Override
        public int getIconWidth() {
            return 16;
        }

        @Override
        public int getIconHeight() {
            return 16;
        }

        @Override
        public void paintIcon(java.awt.Component component, java.awt.Graphics graphics, int x, int y) {
            Graphics2D g = (Graphics2D) graphics.create();
            g.translate(x, y);
            g.setColor(component.getForeground());
            g.setStroke(new BasicStroke(1.3f, BasicStroke.CAP_SQUARE, BasicStroke.JOIN_MITER));
            g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
            switch (name) {
                case "minimize" -> g.drawLine(3, 11, 13, 11);
                case "maximize" -> g.drawRect(3, 3, 10, 10);
                case "restore" -> {
                    g.drawRect(5, 3, 8, 8);
                    g.drawLine(3, 6, 3, 13);
                    g.drawLine(3, 13, 10, 13);
                    g.drawLine(3, 6, 5, 6);
                }
                case "fullscreen" -> {
                    g.drawLine(2, 6, 2, 2);
                    g.drawLine(2, 2, 6, 2);
                    g.drawLine(10, 2, 14, 2);
                    g.drawLine(14, 2, 14, 6);
                    g.drawLine(2, 10, 2, 14);
                    g.drawLine(2, 14, 6, 14);
                    g.drawLine(10, 14, 14, 14);
                    g.drawLine(14, 10, 14, 14);
                }
                case "fullscreen-exit" -> {
                    g.drawLine(2, 5, 5, 5);
                    g.drawLine(5, 2, 5, 5);
                    g.drawLine(11, 5, 14, 5);
                    g.drawLine(11, 2, 11, 5);
                    g.drawLine(2, 11, 5, 11);
                    g.drawLine(5, 11, 5, 14);
                    g.drawLine(11, 11, 14, 11);
                    g.drawLine(11, 11, 11, 14);
                }
                case "close" -> {
                    g.drawLine(4, 4, 12, 12);
                    g.drawLine(12, 4, 4, 12);
                }
                default -> throw new IllegalArgumentException("Unknown window icon: " + name);
            }
            g.dispose();
        }
    }

    private JPanel createScreenPanel() {
        JPanel column = new JPanel(new BorderLayout(0, 12));
        column.setOpaque(false);

        JPanel stateCard = cardPanel();
        stateCard.setLayout(new BorderLayout(0, 10));
        JLabel statusTitle = new JLabel("ESTADO");
        style(statusTitle, 11, Font.BOLD, TEXT);
        style(status, 12, Font.PLAIN, TEXT);
        status.setVerticalAlignment(SwingConstants.TOP);
        stateCard.add(statusTitle, BorderLayout.NORTH);
        stateCard.add(status, BorderLayout.CENTER);
        connectButton.addActionListener(event -> connectBulb());
        disconnectButton.addActionListener(event -> disconnectBulb());
        listenStripButton.setToolTipText(
            "Escucha los anuncios de TuyaAPP durante 20 segundos para sincronizar la tira LED."
        );
        listenStripButton.addActionListener(event -> listenToStrip());
        JPanel connectionControls = new JPanel(new BorderLayout(0, 8));
        connectionControls.setOpaque(false);
        JPanel bulbControls = new JPanel(new GridLayout(1, 2, 8, 8));
        bulbControls.setOpaque(false);
        bulbControls.add(connectButton);
        bulbControls.add(disconnectButton);
        connectionControls.add(bulbControls, BorderLayout.NORTH);
        connectionControls.add(listenStripButton, BorderLayout.SOUTH);
        stateCard.add(connectionControls, BorderLayout.SOUTH);

        JPanel screenCard = cardPanel();
        screenCard.setLayout(new BorderLayout(0, 12));
        JPanel screenHeader = new JPanel(new GridLayout(2, 1, 0, 4));
        screenHeader.setOpaque(false);
        JLabel screenTitle = new JLabel("LECTURA DE PANTALLA");
        style(screenTitle, 11, Font.BOLD, TEXT);
        JLabel screenDescription = new JLabel("Elige una pantalla y revisa la vista previa · ganancia hasta 1000%");
        style(screenDescription, 11, Font.PLAIN, MUTED);
        screenHeader.add(screenTitle);
        screenHeader.add(screenDescription);
        screenCard.add(screenHeader, BorderLayout.NORTH);

        JPanel screenOptions = new JPanel(new BorderLayout(0, 8));
        screenOptions.setOpaque(false);
        monitorSelector.setEnabled(false);
        monitorSelector.setBackground(new Color(28, 31, 37));
        monitorSelector.setForeground(TEXT);
        monitorSelector.addActionListener(event -> requestMonitorPreview());
        screenOptions.add(monitorSelector, BorderLayout.NORTH);

        monitorPreview.setOpaque(true);
        monitorPreview.setBackground(new Color(28, 31, 37));
        monitorPreview.setForeground(MUTED);
        monitorPreview.setPreferredSize(new Dimension(320, 180));
        monitorPreview.setBorder(BorderFactory.createLineBorder(BORDER));
        screenOptions.add(monitorPreview, BorderLayout.CENTER);

        intensity.setOpaque(false);
        intensity.setForeground(TEXT);
        intensity.setMajorTickSpacing(300);
        intensity.setPaintTicks(true);
        intensity.setPaintLabels(true);
        intensity.setLabelTable(intensityLabels());
        intensity.addChangeListener(this::intensityChanged);
        screenOptions.add(intensity, BorderLayout.SOUTH);
        screenCard.add(screenOptions, BorderLayout.CENTER);

        startButton.addActionListener(event -> startReading());
        stopButton.addActionListener(event -> stopReading());
        JPanel controls = new JPanel(new GridLayout(1, 2, 10, 0));
        controls.setOpaque(false);
        controls.add(startButton);
        controls.add(stopButton);
        screenCard.add(controls, BorderLayout.SOUTH);

        column.add(stateCard, BorderLayout.NORTH);
        column.add(screenCard, BorderLayout.CENTER);
        return column;
    }

    private JPanel createManualPanel() {
        JPanel panel = cardPanel();
        panel.setLayout(new BorderLayout(0, 10));

        JPanel heading = new JPanel(new GridLayout(2, 1, 0, 4));
        heading.setOpaque(false);
        JLabel title = new JLabel("COLOR MANUAL");
        style(title, 11, Font.BOLD, TEXT);
        JLabel description = new JLabel("Tono en el aro; saturación y brillo en el triángulo.");
        style(description, 11, Font.PLAIN, MUTED);
        heading.add(title);
        heading.add(description);
        panel.add(heading, BorderLayout.NORTH);

        panel.add(colorPicker, BorderLayout.CENTER);

        JPanel controls = new JPanel(new BorderLayout(10, 0));
        controls.setOpaque(false);
        colorSwatch.setBackground(previewColor);
        colorSwatch.setPreferredSize(new Dimension(34, 36));
        colorSwatch.setBorder(BorderFactory.createLineBorder(BORDER));
        controls.add(colorSwatch, BorderLayout.WEST);

        JPanel codeAndButton = new JPanel(new BorderLayout(8, 8));
        codeAndButton.setOpaque(false);
        JPanel codeRow = new JPanel(new BorderLayout(8, 0));
        codeRow.setOpaque(false);
        JLabel codeLabel = new JLabel("HEX");
        style(codeLabel, 10, Font.BOLD, MUTED);
        codeRow.add(codeLabel, BorderLayout.WEST);
        hexField.setText("#3866E8");
        hexField.setFont(new Font("Consolas", Font.BOLD, 14));
        hexField.setForeground(TEXT);
        hexField.setCaretColor(TEXT);
        hexField.setBackground(new Color(28, 31, 37));
        hexField.setBorder(BorderFactory.createCompoundBorder(
            BorderFactory.createLineBorder(BORDER),
            new EmptyBorder(7, 9, 7, 9)
        ));
        hexField.getDocument().addDocumentListener(new javax.swing.event.DocumentListener() {
            private void updatePreview() {
                try {
                    setPreview(parseColor(hexField.getText()), true);
                } catch (IllegalArgumentException ignored) {
                    hexField.setBorder(BorderFactory.createCompoundBorder(
                        BorderFactory.createLineBorder(new Color(235, 90, 90)),
                        new EmptyBorder(7, 9, 7, 9)
                    ));
                }
            }

            @Override
            public void insertUpdate(javax.swing.event.DocumentEvent event) {
                updatePreview();
            }

            @Override
            public void removeUpdate(javax.swing.event.DocumentEvent event) {
                updatePreview();
            }

            @Override
            public void changedUpdate(javax.swing.event.DocumentEvent event) {
                updatePreview();
            }
        });
        hexField.addActionListener(event -> applyManualColor());
        codeRow.add(hexField, BorderLayout.CENTER);
        codeAndButton.add(codeRow, BorderLayout.NORTH);
        applyButton.addActionListener(event -> applyManualColor());
        codeAndButton.add(applyButton, BorderLayout.SOUTH);
        controls.add(codeAndButton, BorderLayout.CENTER);
        panel.add(controls, BorderLayout.SOUTH);

        return panel;
    }

    private void startBackend() {
        startButton.setEnabled(false);
        stopButton.setEnabled(false);
        applyButton.setEnabled(false);
        Thread starter = new Thread(() -> {
            try {
                Path root = projectRoot();
                Process process = new ProcessBuilder("python", "-m", "Control.luz_backend")
                    .directory(root.toFile())
                    .start();
                if (closing) {
                    process.destroyForcibly();
                    return;
                }
                backend = process;
                backendInput = new BufferedWriter(
                    new OutputStreamWriter(process.getOutputStream())
                );
                new Thread(() -> readBackendOutput(process), "tuya-output").start();
                new Thread(() -> readBackendErrors(process), "tuya-errors").start();
            } catch (IOException exception) {
                SwingUtilities.invokeLater(() -> {
                    status.setText("No se pudo iniciar Python: " + exception.getMessage());
                    JOptionPane.showMessageDialog(
                        frame,
                        "Asegúrate de que Python y sus dependencias estén instalados.",
                        "No se pudo iniciar el controlador",
                        JOptionPane.ERROR_MESSAGE
                    );
                });
            }
        }, "start-tuya-backend");
        starter.setDaemon(true);
        starter.start();
    }

    private Path projectRoot() {
        Path current = Path.of(System.getProperty("user.dir")).toAbsolutePath();
        if (Files.isDirectory(current.resolve("Control"))) {
            return current;
        }
        if (current.getFileName() != null
            && current.getFileName().toString().equalsIgnoreCase("Control")
            && Files.exists(current.resolve("luz_backend.py"))) {
            return current.getParent();
        }
        return current;
    }

    private void readBackendOutput(Process process) {
        try (BufferedReader reader = new BufferedReader(
            new InputStreamReader(process.getInputStream())
        )) {
            String line;
            while ((line = reader.readLine()) != null) {
                String message = line;
                SwingUtilities.invokeLater(() -> handleBackendMessage(message));
            }
        } catch (IOException exception) {
            SwingUtilities.invokeLater(() -> status.setText("Error leyendo el controlador."));
        }
        try {
            int exitCode = process.waitFor();
            backendReady = false;
            SwingUtilities.invokeLater(() -> {
                if (!closing && exitCode != 0) {
                    status.setText("El controlador finalizó con error (" + exitCode + ").");
                }
                refreshControls();
            });
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
        }
    }

    private void readBackendErrors(Process process) {
        try (BufferedReader reader = new BufferedReader(
            new InputStreamReader(process.getErrorStream())
        )) {
            String line;
            while ((line = reader.readLine()) != null) {
                String message = line;
                SwingUtilities.invokeLater(() -> {
                    if (!closing && !message.isBlank()) {
                        status.setText("Controlador: " + message);
                    }
                });
            }
        } catch (IOException exception) {
            if (!closing) {
                SwingUtilities.invokeLater(() -> status.setText("Error leyendo los mensajes del controlador."));
            }
        }
    }

    private void handleBackendMessage(String line) {
        String[] parts = line.split("\t", 2);
        String event = parts[0];
        String value = parts.length > 1 ? parts[1] : "";
        switch (event) {
            case "READY" -> {
                backendReady = true;
                status.setText("Conecta el bombillo para configurar la luz.");
                sendCommand("LIST_MONITORS");
                refreshControls();
            }
            case "MONITORS" -> updateMonitorOptions(value);
            case "PREVIEW" -> updateMonitorPreview(value);
            case "PREVIEW_ERROR" -> showMonitorPreviewError(value);
            case "STATUS" -> status.setText(value);
            case "TIRA_LISTENING" -> {
                listeningStrip = Boolean.parseBoolean(value);
                refreshControls();
                if (listeningStrip) {
                    status.setText("Escuchando TuyaAPP: cambia el estado o color de la tira durante 20 segundos.");
                }
            }
            case "TIRA_LISTEN_ERROR" -> status.setText("Error al escuchar TuyaAPP: " + value);
            case "ERROR" -> {
                connecting = false;
                stopping = false;
                refreshControls();
                status.setText("Error: " + value);
            }
            case "CONNECTION" -> {
                connected = Boolean.parseBoolean(value);
                connecting = false;
                stopping = false;
                if (!connected) {
                    reading = false;
                }
                refreshControls();
                if (!status.getText().startsWith("Error:")) {
                    status.setText(connected
                        ? "Bombillo conectado. Ya puedes configurar color y lectura de pantalla."
                        : "Bombillo desconectado.");
                }
            }
            case "READING" -> {
                reading = Boolean.parseBoolean(value);
                connecting = false;
                stopping = false;
                if (!reading) {
                    colorPicker.setColor(previewColor);
                }
                refreshControls();
                if (reading) {
                    status.setText("Leyendo la pantalla y actualizando el bombillo.");
                } else if (!status.getText().startsWith("Error:")) {
                    status.setText("Lectura detenida. Elige un color manual o vuelve a iniciar.");
                }
            }
            case "COLOR" -> {
                Color detected = parseColor(value);
                setPreview(detected, false);
                updateButtonColors(detected);
            }
            case "APPLIED" -> {
                connecting = false;
                Color applied = parseColor(value);
                setPreview(applied, true);
                refreshControls();
                status.setText("Color aplicado: " + value.toUpperCase());
            }
            case "CLOSED" -> status.setText("Controlador cerrado.");
            default -> status.setText("Mensaje del controlador: " + line);
        }
    }

    private void connectBulb() {
        if (sendCommand("CONNECT")) {
            connecting = true;
            refreshControls();
            status.setText("Buscando y conectando el bombillo...");
        }
    }

    private void disconnectBulb() {
        if (sendCommand("DISCONNECT")) {
            stopping = true;
            refreshControls();
            status.setText("Deteniendo la lectura y desconectando...");
        }
    }

    private void listenToStrip() {
        if (sendCommand("LISTEN_TIRA")) {
            listeningStrip = true;
            refreshControls();
            status.setText("Escuchando TuyaAPP: cambia el estado o color de la tira durante 20 segundos.");
        }
    }

    private void startReading() {
        MonitorOption selected = (MonitorOption) monitorSelector.getSelectedItem();
        if (selected == null) {
            status.setText("No hay pantallas disponibles para leer.");
            return;
        }
        if (sendCommand("START\t" + intensity.getValue() + "\t" + selected.index())) {
            connecting = true;
            refreshControls();
            status.setText("Conectando con el bombillo...");
        }
    }

    private void stopReading() {
        if (sendCommand("STOP")) {
            stopping = true;
            refreshControls();
            status.setText("Deteniendo la lectura...");
        }
    }

    private void applyManualColor() {
        try {
            Color selected = parseColor(hexField.getText());
            colorPicker.setColor(selected);
            setPreview(selected, false);
            String hex = toHex(selected);
            if (sendCommand("COLOR\t" + hex + "\t" + intensity.getValue())) {
                connecting = true;
                refreshControls();
                status.setText("Aplicando " + hex + "...");
            }
        } catch (IllegalArgumentException exception) {
            status.setText("Código HEX inválido. Usa el formato #RRGGBB.");
            hexField.setBorder(BorderFactory.createCompoundBorder(
                BorderFactory.createLineBorder(new Color(235, 90, 90)),
                new EmptyBorder(7, 9, 7, 9)
            ));
        }
    }

    private boolean sendCommand(String command) {
        if (!backendReady || backendInput == null) {
            status.setText("El controlador todavía no está disponible.");
            return false;
        }
        try {
            backendInput.write(command);
            backendInput.newLine();
            backendInput.flush();
            return true;
        } catch (IOException exception) {
            status.setText("No se pudo enviar el comando: " + exception.getMessage());
            return false;
        }
    }

    private void closeBackend() {
        if (closing) {
            return;
        }
        closing = true;
        frame.setEnabled(false);
        if (backendReady) {
            sendCommand("CLOSE");
        }
        Thread closer = new Thread(() -> {
            Process process = backend;
            if (process != null) {
                try {
                    if (!process.waitFor(5, TimeUnit.SECONDS)) {
                        process.destroyForcibly();
                    }
                } catch (InterruptedException exception) {
                    Thread.currentThread().interrupt();
                    process.destroyForcibly();
                }
            }
            SwingUtilities.invokeLater(frame::dispose);
        }, "close-tuya-backend");
        closer.setDaemon(true);
        closer.start();
    }

    private void refreshControls() {
        boolean busy = reading || connecting;
        connectButton.setEnabled(backendReady && !connected && !busy);
        disconnectButton.setEnabled(backendReady && connected && !connecting && !stopping);
        startButton.setEnabled(backendReady && connected && !busy);
        stopButton.setEnabled(backendReady && connected && reading && !stopping);
        applyButton.setEnabled(backendReady && connected && !busy);
        hexField.setEnabled(connected && !busy);
        colorPicker.setEnabled(connected && !busy);
        intensity.setEnabled(connected && !busy);
        monitorSelector.setEnabled(backendReady && monitorsLoaded && !busy);
        listenStripButton.setEnabled(backendReady && !listeningStrip && !connecting);
        listenStripButton.setText(listeningStrip
            ? "Escuchando TuyaAPP..."
            : "Escuchar TuyaAPP (20 s)");
    }

    private void updateMonitorOptions(String value) {
        monitorsLoaded = false;
        monitorSelector.removeAllItems();
        String[] monitors = value.isBlank() ? new String[0] : value.split(";");
        for (String monitor : monitors) {
            String[] parts = monitor.split("\\|", 2);
            if (parts.length != 2) {
                continue;
            }
            try {
                int index = Integer.parseInt(parts[0]);
                monitorSelector.addItem(new MonitorOption(index, "Pantalla " + parts[0] + " (" + parts[1] + ")"));
            } catch (NumberFormatException exception) {
                monitorsLoaded = false;
                status.setText("El controlador devolvió una pantalla con formato inválido.");
                refreshControls();
                return;
            }
        }
        if (monitorSelector.getItemCount() > 0) {
            monitorSelector.addItem(new MonitorOption(0, "Todas las pantallas"));
            monitorsLoaded = true;
            status.setText("Pantallas disponibles. Conecta el bombillo para comenzar.");
            requestMonitorPreview();
        } else {
            monitorsLoaded = false;
            monitorPreview.setIcon(null);
            monitorPreview.setText("No se detectaron pantallas disponibles.");
            status.setText("No se detectaron pantallas disponibles.");
        }
        refreshControls();
    }

    private void requestMonitorPreview() {
        if (!monitorsLoaded || !backendReady) {
            return;
        }
        MonitorOption selected = (MonitorOption) monitorSelector.getSelectedItem();
        if (selected == null) {
            return;
        }
        monitorPreview.setIcon(null);
        monitorPreview.setText(selected.index() == 0
            ? "La vista previa no está disponible para todas las pantallas."
            : "Cargando vista previa...");
        if (selected.index() != 0) {
            sendCommand("PREVIEW\t" + selected.index());
        }
    }

    private void updateMonitorPreview(String value) {
        String[] parts = value.split("\t", 2);
        if (parts.length != 2) {
            return;
        }
        MonitorOption selected = (MonitorOption) monitorSelector.getSelectedItem();
        if (selected == null || !Integer.toString(selected.index()).equals(parts[0])) {
            return;
        }
        try {
            byte[] imageBytes = Base64.getDecoder().decode(parts[1]);
            BufferedImage image = ImageIO.read(new ByteArrayInputStream(imageBytes));
            if (image == null) {
                throw new IOException("La vista previa recibida no es una imagen válida.");
            }
            double scale = Math.min(300.0 / image.getWidth(), 168.0 / image.getHeight());
            int width = Math.max(1, (int) Math.round(image.getWidth() * scale));
            int height = Math.max(1, (int) Math.round(image.getHeight() * scale));
            monitorPreview.setText("");
            monitorPreview.setIcon(new ImageIcon(image.getScaledInstance(width, height, Image.SCALE_SMOOTH)));
        } catch (IllegalArgumentException | IOException exception) {
            monitorPreview.setIcon(null);
            monitorPreview.setText("No se pudo mostrar la vista previa.");
            status.setText("Error al decodificar la vista previa: " + exception.getMessage());
        }
    }

    private void showMonitorPreviewError(String value) {
        String[] parts = value.split("\t", 2);
        if (parts.length != 2) {
            return;
        }
        MonitorOption selected = (MonitorOption) monitorSelector.getSelectedItem();
        if (selected == null || !Integer.toString(selected.index()).equals(parts[0])) {
            return;
        }
        monitorPreview.setIcon(null);
        monitorPreview.setText("No se pudo capturar esta pantalla.");
        status.setText("Error en vista previa: " + parts[1]);
    }

    private static final class MonitorOption {
        private final int index;
        private final String label;

        private MonitorOption(int index, String label) {
            this.index = index;
            this.label = label;
        }

        private int index() {
            return index;
        }

        @Override
        public String toString() {
            return label;
        }
    }

    private void intensityChanged(ChangeEvent event) {
        intensity.setToolTipText("Intensidad: " + intensity.getValue() + "%");
    }

    private void pickerChanged(Color color) {
        setPreview(color, false);
    }

    private void setPreview(Color color, boolean updatePicker) {
        previewColor = color;
        colorSwatch.setBackground(color);
        String hex = toHex(color);
        if (!hexField.getText().equalsIgnoreCase(hex)) {
            hexField.setText(hex);
        }
        if (updatePicker) {
            colorPicker.setColor(color);
        }
        hexField.setBorder(BorderFactory.createCompoundBorder(
            BorderFactory.createLineBorder(BORDER),
            new EmptyBorder(7, 9, 7, 9)
        ));
    }

    private Hashtable<Integer, JLabel> intensityLabels() {
        Hashtable<Integer, JLabel> labels = new Hashtable<>();
        for (int value : new int[]{100, 400, 700, 1000}) {
            JLabel label = new JLabel(value + "%");
            label.setForeground(MUTED);
            label.setFont(new Font("Segoe UI", Font.PLAIN, 9));
            labels.put(value, label);
        }
        return labels;
    }

    private JPanel cardPanel() {
        JPanel panel = new JPanel();
        panel.setBackground(CARD);
        panel.setBorder(BorderFactory.createCompoundBorder(
            BorderFactory.createLineBorder(BORDER),
            new EmptyBorder(16, 16, 16, 16)
        ));
        return panel;
    }

    private JButton actionButton(String text, boolean primary) {
        JButton button = new JButton(text);
        button.setFont(new Font("Segoe UI", Font.BOLD, 12));
        button.setFocusPainted(false);
        button.setOpaque(true);
        button.setBorder(new EmptyBorder(10, 14, 10, 14));
        button.setBackground(primary ? ACCENT : new Color(58, 62, 71));
        button.setForeground(primary ? new Color(16, 32, 25) : TEXT);
        button.setEnabled(false);
        interfaceButtons.add(button);
        return button;
    }

    private void updateButtonColors(Color color) {
        double luminance = (
            0.2126 * color.getRed()
            + 0.7152 * color.getGreen()
            + 0.0722 * color.getBlue()
        ) / 255;
        Color foreground = luminance > 0.55 ? new Color(23, 25, 30) : Color.WHITE;
        for (JButton button : interfaceButtons) {
            button.setBackground(color);
            button.setForeground(foreground);
            button.repaint();
        }
    }

    private void style(JLabel label, int size, int weight, Color color) {
        label.setFont(new Font("Segoe UI", weight, size));
        label.setForeground(color);
    }

    private Color parseColor(String code) {
        String value = code.trim();
        if (value.startsWith("#")) {
            value = value.substring(1);
        }
        if (!value.matches("[0-9a-fA-F]{6}")) {
            throw new IllegalArgumentException("Expected RRGGBB");
        }
        return new Color(Integer.parseInt(value, 16));
    }

    private String toHex(Color color) {
        return String.format(
            "#%02X%02X%02X",
            color.getRed(),
            color.getGreen(),
            color.getBlue()
        );
    }

    @SuppressWarnings("serial")
    private final class ResponsiveWorkspace extends JPanel {
        private final JPanel left;
        private final JPanel right;

        private ResponsiveWorkspace(JPanel left, JPanel right) {
            this.left = left;
            this.right = right;
            setLayout(null);
            setOpaque(false);
            add(left);
            add(right);
        }

        @Override
        public Dimension getPreferredSize() {
            return new Dimension(900, 600);
        }

        @Override
        public Dimension getMinimumSize() {
            return new Dimension(600, 500);
        }

        @Override
        public void doLayout() {
            Insets insets = getInsets();
            int width = getWidth() - insets.left - insets.right;
            int height = getHeight() - insets.top - insets.bottom;
            int gap = 14;
            int x = insets.left;
            int y = insets.top;
            if (width >= 680) {
                int leftWidth = (int) ((width - gap) * 0.42);
                left.setBounds(x, y, leftWidth, height);
                right.setBounds(x + leftWidth + gap, y, width - leftWidth - gap, height);
            } else {
                int leftHeight = Math.min(255, Math.max(205, height * 2 / 5));
                left.setBounds(x, y, width, leftHeight);
                right.setBounds(x, y + leftHeight + gap, width, height - leftHeight - gap);
            }
        }
    }

    @SuppressWarnings("serial")
    private static final class ColorPicker extends JPanel {
        private double hue = 220;
        private double saturation = 0.8;
        private double brightness = 0.9;
        private BufferedImage wheelImage;
        private BufferedImage triangleImage;
        private int renderedSize = -1;
        private int originX;
        private int originY;
        private final Consumer<Color> onChange;

        private ColorPicker(Consumer<Color> onChange) {
            this.onChange = onChange;
            setOpaque(false);
            setPreferredSize(new Dimension(380, 380));
            setMinimumSize(new Dimension(190, 190));
            MouseAdapter mouse = new MouseAdapter() {
                @Override
                public void mousePressed(MouseEvent event) {
                    select(event.getX(), event.getY());
                }

                @Override
                public void mouseDragged(MouseEvent event) {
                    select(event.getX(), event.getY());
                }
            };
            addMouseListener(mouse);
            addMouseMotionListener(mouse);
        }

        @Override
        protected void paintComponent(Graphics graphics) {
            super.paintComponent(graphics);
            int size = Math.min(getWidth(), getHeight());
            size = Math.min(500, size / 8 * 8);
            if (size < 160) {
                return;
            }
            if (size != renderedSize) {
                render(size);
            }
            originX = (getWidth() - size) / 2;
            originY = (getHeight() - size) / 2;
            Graphics2D g = (Graphics2D) graphics.create();
            g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
            g.drawImage(wheelImage, originX, originY, null);
            g.drawImage(triangleImage, originX, originY, null);
            drawMarkers(g, size);
            g.dispose();
        }

        private void render(int size) {
            renderedSize = size;
            wheelImage = new BufferedImage(size, size, BufferedImage.TYPE_INT_ARGB);
            double center = size / 2.0;
            double outer = size * 0.486;
            double inner = size * 0.389;
            for (int y = 0; y < size; y++) {
                for (int x = 0; x < size; x++) {
                    double dx = x - center;
                    double dy = y - center;
                    double radius = Math.hypot(dx, dy);
                    if (radius >= inner && radius <= outer) {
                        float angle = (float) ((Math.atan2(dy, dx) / (Math.PI * 2) + 1) % 1);
                        wheelImage.setRGB(x, y, Color.HSBtoRGB(angle, 1, 1) | 0xFF000000);
                    }
                }
            }
            triangleImage = new BufferedImage(size, size, BufferedImage.TYPE_INT_ARGB);
            double[][] points = trianglePoints(size);
            double[] a = points[0];
            double[] b = points[1];
            double[] c = points[2];
            double denominator = (b[1] - c[1]) * (a[0] - c[0])
                + (c[0] - b[0]) * (a[1] - c[1]);
            int hueRgb = Color.HSBtoRGB((float) (hue / 360), 1, 1);
            double hueRed = ((hueRgb >> 16) & 0xFF) / 255.0;
            double hueGreen = ((hueRgb >> 8) & 0xFF) / 255.0;
            double hueBlue = (hueRgb & 0xFF) / 255.0;
            for (int y = 0; y < size; y++) {
                for (int x = 0; x < size; x++) {
                    double wa = ((b[1] - c[1]) * (x - c[0])
                        + (c[0] - b[0]) * (y - c[1])) / denominator;
                    double wb = ((c[1] - a[1]) * (x - c[0])
                        + (a[0] - c[0]) * (y - c[1])) / denominator;
                    double wc = 1 - wa - wb;
                    if (wa >= 0 && wb >= 0 && wc >= 0) {
                        int red = (int) Math.round((wa * hueRed + wb) * 255);
                        int green = (int) Math.round((wa * hueGreen + wb) * 255);
                        int blue = (int) Math.round((wa * hueBlue + wb) * 255);
                        triangleImage.setRGB(x, y, 0xFF000000 | red << 16 | green << 8 | blue);
                    }
                }
            }
        }

        private double[][] trianglePoints(int size) {
            double center = size / 2.0;
            return new double[][]{
                {center, center - size * 0.318},
                {center - size * 0.275, center + size * 0.161},
                {center + size * 0.275, center + size * 0.161},
            };
        }

        private void drawMarkers(Graphics2D g, int size) {
            double center = size / 2.0;
            double radius = size * (0.486 + 0.389) / 2.0;
            double angle = hue / 360 * Math.PI * 2;
            int x = originX + (int) Math.round(center + Math.cos(angle) * radius);
            int y = originY + (int) Math.round(center + Math.sin(angle) * radius);
            g.setColor(BACKGROUND);
            g.fillOval(x - 9, y - 9, 18, 18);
            g.setColor(Color.WHITE);
            g.fillOval(x - 7, y - 7, 14, 14);

            double wa = saturation * brightness;
            double wb = (1 - saturation) * brightness;
            double wc = 1 - brightness;
            double[][] points = trianglePoints(size);
            x = originX + (int) Math.round(wa * points[0][0] + wb * points[1][0] + wc * points[2][0]);
            y = originY + (int) Math.round(wa * points[0][1] + wb * points[1][1] + wc * points[2][1]);
            g.setColor(BACKGROUND);
            g.fillOval(x - 9, y - 9, 18, 18);
            g.setColor(Color.WHITE);
            g.fillOval(x - 7, y - 7, 14, 14);
            g.setColor(getSelectedColor());
            g.fillOval(x - 4, y - 4, 8, 8);
        }

        private void select(int mouseX, int mouseY) {
            if (!isEnabled() || renderedSize < 160) {
                return;
            }
            double x = mouseX - originX;
            double y = mouseY - originY;
            double center = renderedSize / 2.0;
            double radius = Math.hypot(x - center, y - center);
            if (radius >= renderedSize * 0.37 && radius <= renderedSize * 0.51) {
                hue = (Math.toDegrees(Math.atan2(y - center, x - center)) + 360) % 360;
                render(renderedSize);
            } else {
                double[][] points = trianglePoints(renderedSize);
                double[] a = points[0];
                double[] b = points[1];
                double[] c = points[2];
                double denominator = (b[1] - c[1]) * (a[0] - c[0])
                    + (c[0] - b[0]) * (a[1] - c[1]);
                double wa = ((b[1] - c[1]) * (x - c[0])
                    + (c[0] - b[0]) * (y - c[1])) / denominator;
                double wb = ((c[1] - a[1]) * (x - c[0])
                    + (a[0] - c[0]) * (y - c[1])) / denominator;
                double wc = 1 - wa - wb;
                if (Math.min(wa, Math.min(wb, wc)) < -0.02) {
                    return;
                }
                wa = Math.max(0, wa);
                wb = Math.max(0, wb);
                wc = Math.max(0, wc);
                double total = wa + wb + wc;
                wa /= total;
                wb /= total;
                brightness = wa + wb;
                saturation = brightness > 0 ? wa / brightness : 0;
            }
            repaint();
            onChange.accept(getSelectedColor());
        }

        private Color getSelectedColor() {
            return Color.getHSBColor(
                (float) (hue / 360),
                (float) saturation,
                (float) brightness
            );
        }

        private void setColor(Color color) {
            float[] hsb = Color.RGBtoHSB(
                color.getRed(),
                color.getGreen(),
                color.getBlue(),
                null
            );
            hue = hsb[0] * 360.0;
            saturation = hsb[1];
            brightness = hsb[2];
            if (renderedSize >= 160) {
                render(renderedSize);
            }
            repaint();
        }
    }

}
