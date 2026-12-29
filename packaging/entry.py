"""Native direct entry; workers dispatch before importing the GUI."""
if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    from app.runtime import configure_diagnostics
    configure_diagnostics()
    from app.main import main
    main()
